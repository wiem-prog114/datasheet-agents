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

Downloads try up to **6 candidates per model per attempt** by default; override
with `acquire --max-candidates 2` (minimum 1). Direct-PDF-looking URLs are tried
first (URL path ends in `.pdf`, case-insensitive, ignoring query/fragment), with
the existing ranking preserved inside each group. This is only a URL hint: the
downloader still checks the file is a real PDF. Per-candidate failure reasons
remain in job data (`download_errors`). Failed jobs resume using stored search
candidates and the current limit; completed downloads are skipped.

## Status

Phase 0: ports, domain, schema loader, job store, mocks.
Phase 1 (Person A): CleaningAgent, SearchAgent, DownloadAgent, HTTP downloader,
search cache, pipeline + CLI, acquisition CSV.
