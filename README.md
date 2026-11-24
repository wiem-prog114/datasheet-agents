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

## Status

Phase 0 done: ports, domain models, YAML schema loader, SQLite job store, mock
search/downloader, tests. No agents or real providers yet.
