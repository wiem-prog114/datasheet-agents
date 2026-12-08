# datasheet-agents

Multi-agent pipeline: find, download and extract technical data from product
datasheets listed in a CSV. See `AGENTS.md` (rules), `docs/architecture.md`,
`docs/DECISIONS.md`.

## Setup (Windows PowerShell, Python 3.12, existing `.venv`)

```powershell
.\.venv\Scripts\Activate.ps1
python --version                      # must be 3.12.x
python -m pip install -e ".[dev]"
Copy-Item .env.example .env           # then fill in values; never commit .env
```

If importing SQLAlchemy fails with *"An Application Control policy has blocked this
file"*, reinstall it without C extensions:

```powershell
$env:DISABLE_SQLALCHEMY_CEXT = "1"
python -m pip install --force-reinstall --no-deps --no-binary sqlalchemy SQLAlchemy==2.1.9
```

## Search (mock | Tavily)

`SEARCH_PROVIDER` selects the `SearchProvider` adapter:

- `mock` (default): offline, matches sample PDFs in `tests/samples/`; used by
  tests and the cached demo.
- `tavily`: real web search through [Tavily](https://tavily.com) over plain HTTP
  (no SDK). It requires `SEARCH_API_KEY`; a missing key fails before any job starts.

Put the values in `.env` (never commit it), or set them in the shell:

```powershell
$env:SEARCH_PROVIDER = "tavily"
$env:SEARCH_API_KEY = "tvly-..."
python -m orchestrator search-check "Acme" "SunMax 5000"
```

`search-check` runs one real search with the same query wording as `SearchAgent`
and prints rank, URL and title. It never prints the API key. For the full
pipeline with real downloads (`--downloader auto` picks the HTTP downloader when
the provider is not `mock`):

```powershell
$env:SEARCH_PROVIDER = "tavily"
python -m orchestrator acquire --input tests/samples/models_sample.csv --limit 3 --data-dir data/real
```

- Requests use `search_depth=basic`, 8 results by default; the key travels only
  in the `Authorization` header.
- 401/403 fail immediately with a configuration error. 429, 5xx and timeouts are
  retried (4 attempts, exponential backoff), then the job fails.
- Every query is cached in `DATA_DIR/cache/search/` per provider, so re-runs
  spend no search quota. The cache holds results only, never the key.

## LLM (Gemini)

Acquisition uses heuristic ranking by default (`--no-llm`), even if Gemini is
configured. To opt in, set `LLM_PROVIDER=gemini` (the default provider),
`LLM_MODEL` (a Gemini model that supports structured output), and `LLM_API_KEY`
(AI Studio key) in `.env`, then run:

```powershell
$env:SEARCH_PROVIDER = "mock"
python -m orchestrator acquire --llm --input tests/samples/models_sample.csv --limit 3 --data-dir data/demo-llm
```

Search still uses mock candidates. Gemini receives the manufacturer, model, and
candidate URLs, titles, and snippets for ranking. Use a separate data directory
to compare rankings: switching flags does not rerank jobs that finished search.

- Successful answers are cached in `DATA_DIR/cache/llm/` (one JSON per
  model + prompt + system + schema + temperature); cache hits make no API call.
- Transient errors (429, 5xx, timeouts) are retried with exponential backoff
  (default 4 attempts); SDK-level retries are disabled to avoid double retries.
- Missing local configuration prevents `--llm` from starting. API call failures
  fail only the affected job; malformed ranking responses are retried twice,
  then fall back to heuristics. Tests use fakes and make no Gemini API calls.

## Test and lint

```powershell
python -m pytest
python -m ruff check .
python -m ruff format --check .
```

## Acquisition demo (offline, mock search + mock downloader)

```powershell
$env:SEARCH_PROVIDER = "mock"
python -m orchestrator acquire --input tests/samples/models_sample.csv --limit 3 --data-dir data/demo
python -m orchestrator status --data-dir data/demo
python -m orchestrator export --data-dir data/demo --out data/demo/acquisition.csv
```

Re-running `acquire` is safe: finished steps are skipped, FAILED jobs resume from
their last good step (up to `--max-attempts`). Options: `--valid-until-min/max`,
`--downloader auto|mock|http`, `--input-config` (CSV layout).

Downloads try up to **6 candidates per model per attempt** by default in both
`acquire` and `run`; override with `--max-candidates 2` (minimum 1). Direct-PDF-looking
URLs are tried first (URL path ends in `.pdf`, case-insensitive, ignoring
query/fragment), with the existing ranking preserved inside each group. This is
only a URL hint: the downloader still checks the file is a real PDF. Per-candidate
failure reasons remain in job data (`download_errors`). Failed jobs resume using
stored search candidates and the current limit; completed downloads are skipped.

## Official sources and download order

`config/sources.yaml` (override the path with `SOURCES_PATH`) lists the official
domains of known manufacturers and the datasheet aggregators. Manufacturer keys
use the same normalization as the cleaning step, and `aliases` map CSV spellings
(`ST`, `TI`, `Microchip Technology`, ...). A host matches a domain when it is equal
or a subdomain (`www.st.com`); an entry without a dot (`alldatasheet`) matches that
name under every TLD. If the file is missing, ranking and download order keep the
previous behaviour; an invalid file stops the command with a clear error.

- Search heuristic: an official domain adds **+0.5**, a known aggregator subtracts
  **-0.5**; all other signals are unchanged. This is why `st.com` and `ti.com` now
  win even though "STMicroelectronics" / "Texas Instruments" is not in the domain.
- Download order groups candidates as official+direct PDF, direct PDF, then the
  rest; aggregators always come last. Search score order is preserved inside each
  group, and the persisted candidates are not mutated.
- Per-host circuit breaker: after robots.txt, HTTP 403/429 or a non-PDF answer on
  a real HTTP host, the remaining candidates on that host are skipped for this
  attempt (with a note in `download_errors`), freeing the candidate budget for
  other hosts. It is reset on the next attempt.

## Full chain demo (CSV -> validated results)

`run` chains cleaning, search, download, extraction with the selected product
profile, and validation. It needs a configured Gemini key unless `--no-llm` is
used (acquisition only).

```powershell
$env:SEARCH_PROVIDER = "mock"

# Acquisition only: stops at DOWNLOADED and skips extraction/validation.
python -m orchestrator run --input tests/samples/models_sample.csv --profile pv_inverter --limit 3 --data-dir data/full --samples-dir tests/samples --no-llm

# Full chain with Gemini extraction + validation.
python -m orchestrator run --input tests/samples/models_sample.csv --profile pv_inverter --limit 3 --data-dir data/full --samples-dir tests/samples
```

The command writes into `DATA_DIR`:

- `acquisition.csv`: the existing one-row-per-model acquisition export.
- `results.csv`: long format, one row per model and schema field
  (`model_id, field, value, unit, page, snippet, status, reason, source_file`).
- `results.xlsx`: a `results` sheet (same rows) plus a `summary` sheet (statuses,
  field coverage, validation counts, tokens and per-agent latency).

Search ranking stays heuristic in `run`; use `acquire --llm` to rank candidates
with Gemini. Extraction uses the `--profile` folder from `config/profiles/`.
Family datasheets are downloaded once and extracted separately for every model
that shares the same PDF. Re-running `run` resumes failed jobs from their last
good step without repeating finished search/download/extraction work.

## Offline quality report

```powershell
python -m orchestrator report --data-dir data/demo
```

Reads `data/demo/jobs.sqlite` in read-only mode, writes `data/demo/report.md`,
and prints a short batch summary. No credentials, PDFs, or network access are
needed. Success and field coverage use **all jobs** as the denominator. The
report lists failed and not-found models with their reasons, flagged values,
recorded tokens, and average and total latency per measured step. An
acquisition-only run has no extraction fields or validation issues to report.

## Batch dashboard (read-only)

```powershell
python -m streamlit run ui/dashboard.py
```

A read-only view of persisted batches and evaluation folders. The sidebar lists
the subfolders of the data folder (default `DATA_DIR`, else `data/`) that
contain a `jobs.sqlite`; each store is opened with
`SQLiteJobStore(..., read_only=True)`. No network, no LLM, no writes: PDFs are
only rendered in memory with PyMuPDF.

- **French by default**: select **English** using **Langue** in the sidebar.
  Labels, table headers, chart axes and status badges share one translation
  dictionary; stored quotations, validation reasons and model/field identifiers
  remain verbatim evidence.
- **Jury-friendly presentation**: wide layout, bordered KPI cards, green/orange/
  red/grey status badges and a light theme in `.streamlit/config.toml`.
  `client.toolbarMode = "minimal"` hides the deployment toolbar button.
  Defaults when present: batch `final2_mcu30`, evaluation `eval_mcu10_v2`,
  comparisons `final_mcu30 → final2_mcu30` and `eval_mcu10_draftkey → eval_mcu10_v2`;
  `eval_mcu10_final` is labelled outdated. Field names and known validation/OCR
  messages are shown in readable French (English mode and raw data unchanged).
- **Overview** (computed from `jobs.sqlite`): submitted, validated (%), failed,
  not found, non-NA values, overall coverage (non-NA / validated × fields),
  distinct flagged values, validation warning records, ERROR issues and
  **recorded** tokens (cached answers keep their original token counts). With a
  `manual_models.txt`: acquisition breakdown (automatic retained / supplied
  manually / not acquired) and document-identity caveats. Horizontal bar charts
  of statuses and mean latency per step.
- **Models**: one row per model with translated status badges; attempts are
  hidden when all are zero. Source hosts carry an official / aggregator / other
  badge from `config/sources.yaml`. For ids in `data/<run>/manual_models.txt`,
  **fourni manuellement** replaces the stored host and source classification:
  that URL was a failed candidate, not the provenance of the supplied PDF.
  The optional file has one id per line (`#` comments and blank lines ignored).
  Only the PDF filename is shown; hover to see its full path. Full failure
  reasons remain in expanders. **Filtrer par statut** selects one status or all.
- **Quality**: per-field coverage = non-NA values / **validated models**, never
  divided by the whole batch (FAILED and NOT_FOUND models cannot carry values),
  shown as a bar chart and a table with an explicit denominator caption
  (N validated models out of M). Validation warnings are grouped by reason
  and by model, and fields that are `NA` in every validated model are listed.
- **Proof**: pick a model, inspect its field table (value, unit, page, snippet,
  status, reason) with long snippets and reasons wrapped without truncation,
  and see the cited page rendered with the snippet highlighted
  (`page.search_for`).
- **Evaluation**: pick any subfolder of the data folder that contains
  `eval_summary.csv` and read the files written by `eval/runner`
  (`eval_summary.csv`, `eval_models.csv`, `eval_mismatches.csv`). Shows overall
  official runner results (precision, recall, NA correctness, page accuracy with
  their counts), the per-field table and the wrong values. Supplementary
  hand-calculated scores (ambiguous cells excluded, accepted architecture
  formulations) appear in a separate section only for folders declared in
  `config/eval_supplement.yaml` whose runner files match the declared decisions.
  OCR and page-selection notes are in an expander. Without such a folder it says so.
- **Compare**: two independent comparisons. (a) Two pipeline runs (folders with
  `jobs.sqlite`): validated rate, failed models, warnings, errors, tokens and
  measured time side by side, plus the models whose status differs (a model
  missing from one run counts as `absent`). (b) Two evaluation folders: metric
  deltas per field (precision, recall, NA correctness, page accuracy, warnings
  and wrong values), for example `data/eval_mcu10_draftkey` against
  `data/eval_mcu10_v2`.
  The evaluation comparison is split into three narrow tables (precision/recall,
  NA/pages, wrong values/warnings). A caption cautions that different model
  counts are not like-for-like.

Tables are escaped HTML and charts are Vega-Lite specs fed with Arrow data: the
dashboard never imports pandas, which Windows Smart App Control can block.

Missing or empty folders, stores without jobs, missing or empty
`manual_models.txt`, missing evaluation files, missing PDFs, out-of-range pages
and snippets that are not on the page all show a message instead of a
traceback. Tests (`tests/test_dashboard.py`) run offline against temporary job
stores, generated PDFs and small generated evaluation folders.

## Status

Phase 0: ports, domain, schema loader, job store, mocks.
Phase 1 (Person A): CleaningAgent, SearchAgent, DownloadAgent, HTTP downloader,
search cache, pipeline + CLI, acquisition CSV.
Full chain (Person A): `run` command chaining acquisition with extraction and
validation, long-format CSV + Excel report, resumable job states.

Final results (microcontroller profile, details in `docs/results/`):

- `final2_mcu30` (30 models): 29 VALIDATED, 1 FAILED (MSP432P401R not acquired);
  142 non-NA values, coverage 54.4% (142/261 over validated models); 65 flagged
  values (68 warning records), 0 ERROR; 552,308 recorded tokens. Documents: 13
  automatic acquisitions retained, 16 supplied manually, 1 not acquired.
  `VALIDATED` means the checks ran, not that every value is correct.
- Evaluation on 10 verified models (`eval_mcu10_v2`, runner output): precision
  69.2% (27/39), recall 35.5% (27/76), NA correctness 57.1%, page accuracy 51.5%.
  Supplementary hand calculations are in `docs/results/eval_annex.md`.
- Tests: `python -m pytest` gives 228 passed, 5 skipped (local PDFs and the
  Tesseract binary not present). Known limits: OCR not tested on real scans, at
  most 15 pages per document sent to the LLM.

Launch (repo root, PowerShell):

```powershell
.\.venv\Scripts\python.exe -m streamlit run ui/dashboard.py   # batch dashboard
.\.venv\Scripts\python.exe -m streamlit run ui/app.py         # single-PDF extraction
```

Keep `data/final2_mcu30` frozen: `orchestrator report` rewrites `report.md` in the
folder it is given, so run it on a copy.
