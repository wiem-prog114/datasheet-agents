# Agents

Each agent has one role, typed Pydantic input/output, and depends only on ports
and domain. The orchestrator (`orchestrator/pipeline.py`) wires them in order.

## Person A — acquisition

| Agent | Input | Output | LLM | Why it exists |
|---|---|---|---|---|
| CleaningAgent (`agents/cleaning.py`) | `list[ModelRecord]` | `CleaningOutput` (models, rejected rows + reason, warnings) | no | Deterministic normalization: stable ids, power in W, dates, family key, acceptance-date window, dedup. |
| SearchAgent (`agents/search.py`) | `CleanedModel` | `SearchOutput` (ranked `DatasheetCandidate`s, query, `ranked_by`, tokens, latency) | optional | Finds candidate URLs via `SearchProvider` (cached) and ranks them: LLM if injected, else heuristic. |
| DownloadAgent (`agents/download.py`) | `CleanedModel`, candidates | `DownloadOutput` (`DownloadResult`, duplicate_of, reused_existing, errors, latency) | no | Tries candidates in rank order, names `Manufacturer_Model.pdf`, skips existing files, dedups by sha256. |

### Search ranking
The CLI uses heuristics by default; `acquire --llm` injects the Gemini provider.
Heuristic score (0..1): model name in URL/title +0.4, manufacturer in domain +0.25,
`.pdf` link +0.15, datasheet keyword (EN/DE/FR/ES) +0.15, manual/certificate/brochure
-0.3. The LLM prompt asks for the same criteria plus latest revision and language,
returns JSON validated by Pydantic; invalid answers are retried with the error fed
back, then the heuristic takes over. Provider call errors fail the affected job.

### Politeness (HttpDownloader adapter)
Per-domain delay (`REQUEST_DELAY_SECONDS`), identifying User-Agent, robots.txt
checked and cached per host, retries with exponential backoff only for 429/5xx and
network errors, magic-byte PDF check (HTML/captcha/login pages rejected), 50 MB cap.

## Job flow

`PENDING --search--> SEARCHED --download--> DOWNLOADED` (Phase 1 stops here).
No candidate -> `NOT_FOUND`. Exception or all downloads failed -> `FAILED`; the
next run retries from `last_good_status` up to `--max-attempts`. A download retry
uses the persisted ranking and does not repeat search or ranking.

## Person B — understanding
ExtractionAgent, ValidationAgent: documented by Person B.
