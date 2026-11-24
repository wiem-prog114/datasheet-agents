"""Command-line entry point (Typer). Wires adapters into agents and the pipeline.

python -m orchestrator acquire --input tests/samples/models_sample.csv --limit 3
python -m orchestrator status
python -m orchestrator export --out data/acquisition.csv
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Annotated

import typer
from dotenv import load_dotenv

from adapters.cached_search import CachedSearchProvider
from adapters.csv_exporter import CsvExporter
from adapters.csv_input import InputConfig, read_models
from adapters.http_downloader import HttpDownloader
from adapters.mock_downloader import MockDownloader
from adapters.mock_search import MockSearchProvider
from adapters.sqlite_job_store import SQLiteJobStore
from agents.cleaning import CleaningAgent, CleaningConfig
from agents.download import DownloadAgent
from agents.search import SearchAgent
from config import DEFAULT_INPUT_CONFIG_PATH
from config.settings import Settings
from orchestrator.pipeline import AcquisitionPipeline, acquisition_rows
from ports.downloader import Downloader
from ports.search import SearchProvider

app = typer.Typer(add_completion=False, help="Datasheet acquisition pipeline (Person A).")

DEFAULT_SAMPLES = Path("tests/samples")


def _settings(data_dir: Path | None) -> Settings:
    load_dotenv(override=False)  # values go to os.environ only; never printed
    s = Settings.from_env()
    return s.model_copy(update={"data_dir": data_dir}) if data_dir else s


def build_search(settings: Settings, samples_dir: Path) -> SearchProvider:
    """SearchProvider selection. Only 'mock' exists until the real provider is chosen."""
    if settings.search_provider == "mock":
        inner: SearchProvider = MockSearchProvider(samples_dir)
    else:
        raise typer.BadParameter(
            f"SEARCH_PROVIDER={settings.search_provider!r} is not implemented yet; use 'mock'"
        )
    return CachedSearchProvider(
        inner, settings.cache_dir / "search", namespace=settings.search_provider
    )


def build_downloader(kind: str, settings: Settings, samples_dir: Path) -> Downloader:
    if kind == "auto":
        kind = "mock" if settings.search_provider == "mock" else "http"
    if kind == "mock":
        return MockDownloader(samples_dir)
    if kind == "http":
        return HttpDownloader(delay_seconds=settings.request_delay_seconds)
    raise typer.BadParameter(f"unknown downloader {kind!r} (auto|mock|http)")


@app.command()
def acquire(
    input_csv: Annotated[Path, typer.Option("--input", exists=True, dir_okay=False)],
    limit: Annotated[int | None, typer.Option(min=1, help="Only the first N models")] = None,
    data_dir: Annotated[Path | None, typer.Option(help="Overrides DATA_DIR")] = None,
    input_config: Annotated[Path, typer.Option(exists=True)] = DEFAULT_INPUT_CONFIG_PATH,
    downloader: Annotated[str, typer.Option(help="auto | mock | http")] = "auto",
    samples_dir: Annotated[Path, typer.Option(help="Mock adapters' folder")] = DEFAULT_SAMPLES,
    valid_until_min: Annotated[str | None, typer.Option(help="YYYY-MM-DD")] = None,
    valid_until_max: Annotated[str | None, typer.Option(help="YYYY-MM-DD")] = None,
    max_attempts: Annotated[int, typer.Option(min=1)] = 3,
    out: Annotated[Path | None, typer.Option(help="Acquisition CSV path")] = None,
) -> None:
    """Clean -> search -> download, resumable. Re-running skips finished steps."""
    settings = _settings(data_dir)
    records = read_models(input_csv, InputConfig.load(input_config))
    cleaning = CleaningAgent(
        CleaningConfig(
            valid_until_min=date.fromisoformat(valid_until_min) if valid_until_min else None,
            valid_until_max=date.fromisoformat(valid_until_max) if valid_until_max else None,
        )
    )
    store = SQLiteJobStore(settings.db_path)
    try:
        pipeline = AcquisitionPipeline(
            store,
            cleaning,
            SearchAgent(build_search(settings, samples_dir)),
            DownloadAgent(build_downloader(downloader, settings, samples_dir), settings.pdf_dir),
            max_attempts=max_attempts,
        )
        cleaned = pipeline.ingest(records, limit=limit)
        for r in cleaned.rejected:
            typer.echo(f"skipped row {r.row_number} {r.manufacturer} {r.model}: {r.reason}")
        for w in cleaned.warnings:
            typer.echo(f"warning: {w}")
        pipeline.run(only=[m.model_id for m in cleaned.models])
        _print_status(store)
        path = CsvExporter().export(
            acquisition_rows(store.list_jobs()), out or settings.data_dir / "acquisition.csv"
        )
        typer.echo(f"acquisition CSV: {path}")
    finally:
        store.close()


@app.command()
def status(data_dir: Annotated[Path | None, typer.Option()] = None) -> None:
    """Show every job's state."""
    store = SQLiteJobStore(_settings(data_dir).db_path)
    try:
        _print_status(store)
    finally:
        store.close()


@app.command()
def export(
    out: Annotated[Path, typer.Option()],
    data_dir: Annotated[Path | None, typer.Option()] = None,
) -> None:
    """Write the acquisition CSV from the job store."""
    store = SQLiteJobStore(_settings(data_dir).db_path)
    try:
        typer.echo(
            f"acquisition CSV: {CsvExporter().export(acquisition_rows(store.list_jobs()), out)}"
        )
    finally:
        store.close()


def _print_status(store: SQLiteJobStore) -> None:
    for j in store.list_jobs():
        detail = j.data.get("pdf_path") or j.last_error or ""
        typer.echo(f"{j.status.value:<11} {j.model_id:<28} {detail}")


if __name__ == "__main__":
    app()
