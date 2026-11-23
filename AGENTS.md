# AGENTS.md — Multi-Agent Datasheet Collection & Extraction

## Project
Semester project, TWO students, ~2 weeks. Deliverables: commented source code,
output file (CSV/Excel) + folder of downloaded PDFs, technical report
(architecture, tool choices, prompts, evaluation), demo on 30 models with
precision measured against a manual reference.
Input CSV (2-4 columns): Manufacturer ; Model/Type ; AC Power ; Acceptance valid
until. For each model: (1) find and download the datasheet, (2) extract technical
data, (3) produce an exploitable database with a quality report.

## Team split (respect ownership; do not edit the other person's files)
- Person A (Acquire): orchestrator, cleaning, search, download, report, job
  store, input CSV, exports.
- Person B (Understand): extraction, validation, OCR, ground truth, evaluation.
- Shared contract: /ports and /domain. Changes there need both people's approval.
  Each person works on their own git branch and merges via pull request.
- The handoff: A produces PDFs in data/pdfs/ plus DownloadResult metadata; B
  consumes them. B must be able to work from hand-downloaded PDFs without A's code.

## Tech stack (fixed)
- Python 3.12 (NOT 3.14), Pydantic v2, SQLAlchemy + SQLite, PyYAML
- CLI first (Typer). UI is stretch only.
- PDF: PyMuPDF (text + page), pdfplumber (tables), Tesseract OCR fallback
- HTTP: httpx, per-domain rate limiting, retries, robots.txt respected
-  LLM: free-tier API behind the LLMProvider port (default LLM_PROVIDER=gemini);
  model name from env LLM_MODEL. Must handle rate limits: exponential backoff,
  retries, and an on-disk cache of every LLM call (keyed by prompt hash).
- Search: one search API behind SearchProvider (SEARCH_PROVIDER, SEARCH_API_KEY)
- Output: CSV + Excel (openpyxl). MongoDB = stretch only.
- Tests: pytest. Config: .env, never committed.
- Windows developer machine: PowerShell commands, no `make`.

## Security rules (absolute)
- NEVER open, read, print or log .env, secrets folders or API keys.
- Never commit secrets or downloaded PDFs (data/ is gitignored, except a small
  tests/samples/ folder).
- Run `git status` before every commit.

## Architecture: ports & adapters — NON-NEGOTIABLE
- /ports (Protocol/ABC): LLMProvider, SearchProvider, Downloader, PDFReader,
  OCRProvider, Storage, Exporter.
- /adapters: implementations, injected. /domain: Pydantic models and pure logic,
  no external imports.
- Agents import only ports and domain, never httpx, PyMuPDF, LLM or search SDKs.
- /orchestrator is the only place that knows the pipeline order. New agent =
  new class + one registration. No LangChain wrappers.
- The extraction schema is a YAML file (field, type, unit, description,
  synonyms, required). Adding a field must need no code change.

## Agents (REAL distinct roles, typed Pydantic input/output)
1. Orchestrator (A): reads CSV, one job per model, state in SQLite (PENDING,
   SEARCHED, DOWNLOADED, EXTRACTED, VALIDATED, FAILED, NOT_FOUND), resume/retry
   without redoing finished steps, one model's failure never stops the batch.
2. CleaningAgent (A, NO LLM): normalizes names, units (W/kW/kVA), dates; groups
   family models (1 datasheet -> N models); acceptance-date filter
   (e.g. valid until <= 2026-12-31).
3. SearchAgent (A): finds manufacturer site and datasheet URL candidates via
   SearchProvider; LLM ranks them (official domain, right model, latest revision,
   language). Caches every search.
4. DownloadAgent (A, NO LLM): polite download (delay per domain, User-Agent, no
   bulk), checks the file is a real PDF, names it `Manufacturer_Model.pdf`,
   dedups shared datasheets by hash, records URL and date.
5. ExtractionAgent (B): text/tables per page (OCR if scanned), LLM fills the YAML
   schema. EVERY value carries value, unit, source_file, page, snippet (verbatim
   quote), confidence. Missing field = `NA`, never invented.
6. ValidationAgent (B, code first): snippet really exists in the page text;
   extracted power == CSV power (tolerance, unit conversion); plausible ranges;
   model name present in the PDF; flags doubtful values with a reason; for
   family datasheets, checks the right variant column.
7. ReportAgent (A, NO LLM): success rate, not-found, failed downloads, values to
   check manually, per-field coverage, tokens/cost, per-agent latency.

## Reliability rules
- Structured outputs validated by Pydantic; retry N times feeding the error back.
- Code verifies LLM quotes against real PDF text. Quote not found => value NA +
  flagged. Zero unverified values allowed.
- Idempotent steps: re-running never re-downloads or re-extracts a finished job.
- Handle dead links, HTML instead of PDF, captcha/login pages, scanned PDFs,
  multilingual PDFs, one datasheet for several models.
- Be polite to manufacturer sites: rate limit, robots.txt, cache.

## Evaluation (B owns; start early)
/eval/ground_truth.csv: manual reference for 30 models (filled by hand, with
source page). Runner compares output vs ground truth: precision/recall per
field, models found %, correct datasheet %, NA correctness, hallucination count,
latency and cost per model. Export CSV + markdown.

## Docs (feed the report)
/docs: architecture.md (Mermaid), agents.md (schemas, why each exists),
extending.md, DECISIONS.md (running log). Each person documents their own agents.

## Phases (ONE at a time; stop and summarize after each)
0 Setup (A): structure, config, ports, domain models, YAML schema loader, job
  store, mock adapters (mock search, mock downloader with local sample PDFs), tests.
1 Parallel. A: Cleaning -> Search -> Download -> CSV out on 3 models.
  B: extraction on hand-downloaded PDFs, snippet verification.
2 Integration on 5 models, then Validation + power cross-check (B), orchestrator
  resume/retries and family handling (A).
3 Report agent, Excel/CSV export, OCR fallback, evaluation runner.
4 Run 30 models, evaluate, docs, demo script with cached fallback.
Stretch (only when asked): MongoDB, UI, auto-retry with alternative queries.

## Working rules
- Simplest thing that respects the ports. No over-engineering.
- Tests with each agent; run before declaring a phase done.
- Small commits, clear messages. Work on your own branch.
- Ambiguity: write the assumption in docs/DECISIONS.md and proceed; ask only if blocked.
- End of each phase: what works, what's missing, next steps.