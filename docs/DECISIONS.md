# Decisions log

Running log of assumptions and choices (newest last). Settled decisions live in AGENTS.md.

## 2026-11-24 — Phase 0

1. **Domain = PV inverters (assumption).** The input has "AC Power", so the example
   schema targets grid-tied PV inverters. It is just YAML; change it freely.
2. **Real input CSV not available.** `tests/samples/models_sample.csv` is a stand-in.
   Delimiter, encoding and header names are set in `config/input.yaml`; only
   manufacturer and model columns are mandatory (input has 2-4 columns).
3. **Flat top-level packages** (`domain`, `ports`, `adapters`, `config`) to match the
   folder names in AGENTS.md; no `src/` layout.
4. **Ports are `typing.Protocol`** (`runtime_checkable`): adapters need no inheritance,
   tests check conformance with `isinstance`.
5. **Missing value = literal string `"NA"`** (`domain.NA`). Enforced in `ExtractedValue`:
   non-NA requires source_file + page + non-blank snippet; NA can't be `verified`.
6. **Retry semantics.** Jobs keep `last_good_status`. `mark_failed` increments
   `attempts`; `retry` resets to `last_good_status`. `NOT_FOUND` and `VALIDATED`
   are terminal. `create_job` never overwrites (idempotent re-runs).
7. **SearchProvider returns `DatasheetCandidate`s with `score=None`**; ranking belongs to
   the SearchAgent. `Downloader.download(url, dest)` never raises for expected
   failures; it returns `DownloadResult(ok=False, error=...)`.
8. **Family datasheets.** `DownloadResult.model_ids` lists every model a file covers;
   `CleanedModel.family_key` groups them. Dedup is by `sha256`.
9. **Mocks use `mock://samples/<file>` URLs** resolved to `tests/samples/`. Sample
   PDFs are tiny, fictitious, hand-built (one is a family table in German, one is an
   HTML page disguised as `.pdf`).
10. **Settings from environment only.** `Settings.from_env()` reads `os.environ`;
    API keys are `SecretStr`. Loading `.env` (python-dotenv) is added with the CLI in
    Phase 1. Dependencies are pinned and limited to Phase 0 needs; httpx, PyMuPDF,
    pdfplumber, openpyxl, pytesseract and the LLM SDK are added in their phases.
11. **SQLAlchemy installed without C extensions.** Windows Application Control on the
    dev machine blocks SQLAlchemy's compiled `.pyd` modules (`DLL load failed ...
    Application Control policy`). Installing from source with
    `DISABLE_SQLALCHEMY_CEXT=1` gives the pure-Python build; same behaviour, slightly
    slower, which is irrelevant at our scale.

## 2026-11-24 — Phase 1 (Person A: acquisition)

12. **Power parsing.** Bare numbers are watts; W/kW/MW converted to W; decimal comma
    accepted. Unparsable values -> `None` + warning, row kept. *(VA handling superseded
    by 22.)*
13. **Dates are European** when ambiguous (`dd/mm/yyyy`, `dd.mm.yyyy`); ISO also accepted.
14. **Acceptance filter is a window** (`--valid-until-min/--valid-until-max`), off by
    default. Rows without a date are kept unless `keep_missing_date=False`. AGENTS.md's
    example "valid until <= 2026-12-31" is `--valid-until-max 2026-12-31`.
15. **family_key = model name minus its trailing rating number** (`VT-3000` ->
    `volta__vt`). Computed now; used for shared datasheets in Phase 2.
16. **SearchAgent ranks heuristically until an LLM adapter exists.** The LLM path is
    implemented and tested with a fake `LLMProvider`. Only `SEARCH_PROVIDER=mock` is
    wired; other values fail fast with a clear message.
17. **Search cache** = one JSON file per (provider, max_results, query) under
    `DATA_DIR/cache/search/`.
18. **Download tries the top 3 candidates** *(superseded by 28).* Expected failures
    are data, not exceptions.
    A valid PDF already at the target path is reused (idempotent). Same sha256 as a file
    of another model -> the new copy is deleted and the job points to the first file.
19. **Pipeline registry.** `AcquisitionPipeline.register(status, name, step)`; a job is
    only resumed if a step is registered for its status. Step metadata (query,
    candidates, URL, path, hash, latency per agent) lives in `JobState.data`.
20. **Acquisition CSV** uses `;` and UTF-8 with BOM (opens directly in European Excel).
21. **Dependencies added:** httpx 0.28.1, python-dotenv 1.2.4 (CLI loads `.env` into the
    environment without printing it).

## 2026-11-24 — Fix: apparent power

22. **VA/kVA/MVA is not converted to W.** Phase 1 assumed power factor = 1 (VA = W);
    that is wrong for active power and is withdrawn. Apparent-power inputs leave
    `CleanedModel.ac_power_w = None` (the existing "missing" representation) and emit a
    warning naming the row and raw value. The raw input is preserved verbatim in
    `JobState.data["raw"]` and exported as `ac_power_raw` next to `ac_power_w`. W/kW/MW
    conversions are unchanged. If a power factor is later documented per model, the
    conversion can be added then. Shared ports/domain unchanged.

## 2026-11-24 — Gemini LLMProvider adapter (shared)

23. **SDK: `google-genai==3.6.1`** (official). The adapter is the only module that
    imports it; ports/domain unchanged. `GeminiLLMProvider.from_settings(settings)`
    reads `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY` via `Settings`.
24. **LLM cache** = `DATA_DIR/cache/llm/<sha256>.json`; key = provider, model, prompt,
    system, json_schema, temperature (+ cache version). Only successful, non-empty
    answers are stored; the file holds the `LLMResponse`, never credentials. Writes
    are atomic (tmp + replace). Corrupt entries are ignored and recomputed.
25. **One retry loop.** SDK retries off (`HttpRetryOptions(attempts=1)`); the wrapper
    retries 408/429/500/502/503/504 and transport errors, `max_attempts=4`, backoff
    2s·2^n capped at 60s. 401/403/404 or "API key" errors -> `LLMConfigError` (no
    retry); other 4xx and empty answers -> `LLMCallError`. Error text is truncated and
    the key is redacted.
26. **Not wired into the CLI yet**: the acquisition CLI stays offline by default.

## 2026-11-29 — Opt-in CLI ranking (Person A)

27. **Gemini ranking is opt-in via `acquire --llm`.** The CLI injects Gemini into
    `SearchAgent` only when requested. `--no-llm` is the default and constructs
    no Gemini client. Once search succeeds, resume uses the stored ranking and
    preserves its source and token count. Changing flags does not rerank jobs
    that already completed search.

## 2026-12-03 — Download candidate fallback (Person A)

28. **Try up to six candidates per download attempt**, configurable with
    `acquire --max-candidates` (minimum 1) or `DownloadAgent(max_candidates=...)`.
    Stable-sort direct-PDF-looking URLs first: the parsed URL path ends in
    `.pdf`, case-insensitive; query strings and fragments do not affect detection.
    Preserve the existing search score order within each group, without mutating
    persisted candidates. URL shape is only a hint; PDF content checks remain.
29. **Resume and failure metadata are unchanged.** Every attempted candidate's
    expected failure reason remains in `JobState.data["download_errors"]` for
    that attempt, including when a later candidate succeeds. Retrying FAILED
    jobs uses stored search candidates with the current candidate limit; no
    search/ranking is repeated and finished downloads stay skipped. No ports,
    domain contracts, or extraction/validation files changed.
## 2026-12-01 — Tavily SearchProvider (Person A)

30. **Tavily behind `SearchProvider`.** Real web search lives in
    `adapters/tavily_search.py` and uses plain `httpx` (no new SDK).
    `POST https://api.tavily.com/search`, key in the `Authorization: Bearer`
    header, `search_depth="basic"`, `max_results` default 8. Hits map to
    `DatasheetCandidate(url, title, snippet=content, domain=hostname)` with
    `score=None`; ranking stays in `SearchAgent`. Swapping provider means changing
    `build_search()` and `.env`, no agent change.
31. **Why Tavily.** Free tier without a credit card, one JSON endpoint, no client
    SDK to pin, and snippets are usually enough to rank datasheet URLs. Credit
    limits, reset date and rate limits change over time, so they are not
    hardcoded: check the Tavily dashboard. `basic` depth keeps the per-search
    credit cost at the minimum.
32. **Quota protection and errors.** `CachedSearchProvider` still wraps every
    provider (namespace = provider name), so a repeated query costs no credit.
    Only 429/5xx/timeouts are retried: 4 attempts, exponential backoff
    (2s·2ⁿ capped at 30s, request timeout 30s). 401/403 raise
    `SearchConfigError` immediately; other 4xx and malformed answers raise
    `SearchCallError` without retry. The key is never logged or cached and is
    redacted from all error text. Tests use `httpx.MockTransport` only.
33. **`search-check` command.** `python -m orchestrator search-check
    "<manufacturer>" "<model>"` builds the same query as `SearchAgent`, goes
    through the shared cache, and prints rank, URL and title only. It is the
    manual smoke test for a real key; it never prints the key.
## 2026-12-03 — Full chain run command (Person A)

34. **`python -m orchestrator run` extends the same pipeline registry.** With an
    extractor/validator injected, `DOWNLOADED -> extraction -> EXTRACTED ->
    validation -> VALIDATED`; without them (`--no-llm`) the pipeline stops at
    `DOWNLOADED` exactly like `acquire`. Steps are registered only when their
    agents exist, so resume never skips straight past a missing capability.
35. **`run` defaults to Gemini extraction+validation (`--llm`); `--no-llm` is
    acquisition only** and prints that extraction/validation were skipped.
    Search ranking in `run` stays heuristic; Gemini ranking remains opt-in via
    `acquire --llm`. This keeps search deterministic and avoids an extra silent
    API call in the full chain.
36. **Shared extraction wiring lives in `orchestrator/understanding.py`.**
    `scripts/run_extraction.py` and the CLI both call `build_understanding`, so
    profile loading, OCR availability, `multi_value_fields` and agent
    construction cannot drift apart. The factory accepts injectable
    `PDFReader`/`OCRProvider` for offline tests.
37. **Persisted understanding metadata is plain JSON in `JobState.data`**, next
    to the existing ranking/download data: `extraction` (full
    `ExtractionResult` dump), `validation.values` (post-validation values),
    `validation.issues`, token counts, and extraction/validation latencies. PDF
    pages are cached in memory per path for the current process only; resume
    re-reads them, which keeps the job store compact and JSON-serializable.
38. **Family datasheets are deduplicated at download time** (`duplicate_of`
    points to the first file). Each model still runs its own extraction and
    validation against that shared `pdf_path`, with its own target model name.
    Known hashes are seeded from every job status, not only `DOWNLOADED`, so a
    later model can dedup against an already extracted/validated PDF.
39. **Outputs:** `acquisition.csv` is unchanged. `results.csv` is long format
    (`model_id, field, value, unit, page, snippet, status, reason,
    source_file`); `results.xlsx` has `results` and `summary` sheets via the new
    `adapters.excel_exporter.ExcelExporter` (openpyxl, already a dependency).
    Field status is `ERROR`/`WARNING` from validation, `NA` for a missing value,
    otherwise `OK`.
40. **Tests are fully offline** (`tests/test_full_chain.py`): fake search,
    downloader, PDF reader and LLM cover full-chain success, mid-chain failure
    isolation, resume after failure, family PDF sharing and `--no-llm`.

## 2026-12-05 — Offline report (Person A)

41. **Report the stored snapshot.** `report` opens an existing `jobs.sqlite`
    read-only. All jobs count toward success and coverage; fields are discovered
    from saved values, so a field absent everywhere cannot be reported. An empty
    batch has 0% success.
42. **Extraction/validation handoff for reporting.** In `JobState.data`, use
    `extraction` (serialized `ExtractionResult`) and `validation` (serialized
    `ValidationOutput`) when available. Validated values supersede extracted
    values. Count distinct model/field pairs per severity, list every reason,
    and list model-level issues without counting them as flagged field values.
43. **Recorded usage only.** Add search ranking tokens to extraction input and
    output tokens once. Average each `*_latency_s` over jobs that recorded it
    (including zero); use extraction's nested `latency_s` if no flat extraction
    timing exists. Overwritten retry measurements are not recoverable.

## 2026-12-05 — Official-source ranking and domain fallback (Person A)

44. **`config/sources.yaml` + `adapters/sources_loader.py`.** The file lists
    `official_domains` (manufacturer -> domains), optional `aliases` (CSV spelling
    -> manufacturer key) and `aggregator_domains`. Manufacturer keys and aliases
    use the CleaningAgent's `slug()` normalization. A host matches a domain when
    equal or a subdomain. An entry without a dot (`alldatasheet`) is a base name
    matching every TLD, which keeps "all TLDs" short without hardcoding a finite
    list. The loader rejects invalid YAML, non-mapping sections, non-list domain
    values, schemes/ports/paths, unknown alias targets and unknown top-level keys,
    always naming the file and the offending key. `Settings.sources_path` (env
    `SOURCES_PATH`) defaults to `config/sources.yaml`. A missing file returns
    `None` and keeps the previous behaviour; an invalid file stops the CLI with
    exit code 2 before any job starts. Agents receive the parsed `SourceRules`
    object (plain data), never the path or the file handle.
45. **Heuristic ranking.** With rules injected, `SearchAgent` adds +0.5 for an
    official manufacturer domain and subtracts 0.5 for an aggregator; every other
    term and the 0..1 clamp are unchanged. This fixes `st.com` (STMicroelectronics)
    and `ti.com` (Texas Instruments), where the old "manufacturer name in domain"
    bonus never fired. LLM ranking is unchanged.
46. **Download ordering.** Candidates are stably grouped: official + direct PDF
    first, direct PDF, then the rest; aggregators always last. The stored search
    score order is preserved inside a group and the persisted candidate list is
    not modified. Official non-PDF links stay in the "rest" group, as specified.
47. **Per-host circuit breaker.** Within one `DownloadAgent.run`, after a failure
    caused by robots.txt, HTTP 403, HTTP 429 or a non-PDF payload, the other
    candidates on that host are skipped with an explanatory note appended to
    `download_errors`; skipped URLs do not consume `max_candidates`. The breaker
    only applies to real `http(s)` hosts: all `mock://samples/...` URLs share one
    fake host and must still fall through in tests and the offline demo. It resets
    on every run, so resume/retry behaviour is unchanged.
48. **Default `--max-candidates` is 6 for `run` too** (it was 3); `acquire` already
    defaulted to 6. The limit counts real download attempts, not host-skips.

## 2026-12-06 — Read-only batch dashboard

49. **Separate app, read-only.** `ui/dashboard.py` is a new Streamlit app next to
    the existing `ui/app.py` (left untouched). It opens each `jobs.sqlite` with
    `SQLiteJobStore(..., read_only=True)`, makes no network or LLM call and
    writes no file; PDF pages are rendered in memory with PyMuPDF. The sidebar
    defaults to `DATA_DIR` (environment only, `.env` is never loaded or read) and
    lists the subfolders that contain a `jobs.sqlite`.
50. **The dashboard reads the persisted pipeline layout, not a copy.** Values come
    from `extraction` / `validation.values` with `validation.issues` and
    `validation.field_status`; the proof table is produced by
    `orchestrator.pipeline.result_rows`, so it matches `results.csv` exactly.
    Tokens are extraction input + output + `search_llm_tokens`; total time is the
    sum of the flat `search_/download_/extraction_/validation_latency_s` keys;
    WARNING/ERROR counts are the stored `warning_count` / `error_count`.
51. **Degradation instead of tracebacks.** A missing data folder, a folder without
    `jobs.sqlite`, an empty store, an unreadable database, a missing PDF, an
    out-of-range page and a snippet absent from its page each show a message.
    Source badges use `adapters.sources_loader.load_sources`; a missing or invalid
    `config/sources.yaml` simply shows no badge. Tests use a temporary job store
    and a generated PDF, plus `streamlit.testing` AppTest runs for the empty and
    seeded cases.

## 2026-12-07 — Dashboard quality, evaluation and compare tabs

52. **Coverage denominator = validated models.** The Quality tab follows the
    stored `validation.values` (the same snapshot as the pipeline reports) and
    divides each field's non-NA count by the number of models that have such a
    values dict, not by the batch size: FAILED/NOT_FOUND models never had a
    chance to produce a value. A field is "NA everywhere" when its count is zero.
    Warnings are the stored `validation.issues` with severity `WARNING`, grouped
    by exact reason text and by `model_id`; ERROR issues stay in the Overview
    counters and are not mixed into the warning groups.
53. **Evaluation folders are read, never re-run.** A folder qualifies when it
    contains `eval_summary.csv`; `eval_models.csv` and `eval_mismatches.csv` are
    optional. Files are parsed as the `;`/UTF-8-sig CSVs written by
    `CsvExporter`, with the real column names (`precision`, `wrong_values`,
    `expected_page`, `ocr_notes`, `page_selection_note`, ...). Missing ratios are
    recomputed from the stored counts, and `OVERALL` is used as-is when present,
    otherwise aggregated from the per-field rows. An absent folder, an empty CSV
    or a missing column shows a message instead of a traceback.
54. **Compare works on two snapshots only.** Pipeline runs are compared from the
    same `compare_runs` aggregation as the Overview; a model present in only one
    store is reported with status `absent`. Evaluation deltas are B minus A per
    field, with ratio deltas shown in percentage points and warning/wrong-value
    deltas as integers; `OVERALL` stays last.
55. **`manual_models.txt` is optional and read-only.** The file sits next to a
    `jobs.sqlite` (`data/<run>/manual_models.txt`), one model id per line; blank
    lines and `#` comments are ignored. Absent file = column hidden; present but
    empty = column shown with a message; unreadable file = column hidden. The
    dashboard never writes it, and the Models tab still filters by status.
56. **New UI code stays in `ui/dashboard.py`.** `ui/app.py`, `eval/`, `ports/`
    and `domain/` are untouched; the evaluation files are parsed with the
     standard `csv` module instead of importing `eval.runner` (which would drag
     the LLM/PDF stack into the dashboard). Everything remains offline.

## 2026-12-08 — French jury dashboard and visual polish

57. **One bilingual presentation dictionary, French by default.**
    `ui/dashboard.py` centralizes labels, messages, headers, axes and status names
    in `TRANSLATIONS`; a session-local sidebar selector enables English.
    Stored snippets, validation reasons, schema identifiers, model ids and file
    names remain verbatim data, not translated evidence. Read failures show
    translated messages rather than raw English exception text.
58. **Provenance is not a failed candidate URL.** Membership in the optional
    `manual_models.txt` replaces the host and classification badge with
    `fourni manuellement` (English: `supplied manually`). This supersedes the
    separate manual column in decision 55. Other sources always have an
    official/aggregator/other badge, with unknown classification if rules are
    unavailable. PDF names have full-path tooltips; all-zero attempts are hidden.
59. **Readability without changing metrics.** Wide layout, page icon, bordered KPI
    cards and consistent green/orange/red/grey badges; status charts use the same
    palette. Proof tables wrap full escaped snippets/reasons and retain in-memory
    highlighted PDF pages. Quality explicitly states its existing denominator:
    N models with stored validation values out of M total (decision 52 unchanged).
    The six-station caption includes cleaning and reporting, even though only
    four stations have persisted latency measurements.
60. **Demo defaults and shared theme.** Prefer `final_mcu30` as the selected
    snapshot, and `baseline_mcu30` / `final_mcu30` for comparison; otherwise keep
    sorted-folder fallbacks. Always warn that unequal model counts are not a
    like-for-like comparison. The existing tracked `.streamlit/config.toml`
    (previously dark) now supplies a light
    theme and minimal toolbar (no Deploy button); this project-wide Streamlit
    configuration also applies when launching the unchanged `ui/app.py`.
    No pipeline, evaluation runner, network, credentials or LLM is invoked.

