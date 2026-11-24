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

`LLM_PROVIDER=gemini` uses `adapters/gemini_llm.py` (official `google-genai` SDK).
In `.env` set `LLM_MODEL` (any Gemini model name from Google AI Studio) and
`LLM_API_KEY` (AI Studio key). Nothing is hardcoded and the key is never logged.

- Successful answers are cached in `DATA_DIR/cache/llm/` (one JSON per
  model + prompt + system + schema + temperature); re-runs cost no quota.
  Delete that folder to force fresh calls.
- Transient errors (429, 5xx, timeouts) are retried with exponential backoff
  (default 4 attempts); SDK-level retries are disabled to avoid double retries.
- Missing/invalid key or unknown model raises `LLMConfigError` immediately.
- Tests use a fake client and make no network calls. The acquisition CLI is
  still fully offline (heuristic ranking) until the LLM is wired into it.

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

## Status

Phase 0: ports, domain, schema loader, job store, mocks.
Phase 1 (Person A): CleaningAgent, SearchAgent, DownloadAgent, HTTP downloader,
search cache, pipeline + CLI, acquisition CSV.
