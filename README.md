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
