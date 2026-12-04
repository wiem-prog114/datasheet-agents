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
