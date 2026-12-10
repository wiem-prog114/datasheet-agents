"""Command-line entry point (Typer). Wires adapters into agents and the pipeline.

python -m orchestrator acquire --input tests/samples/models_sample.csv --limit 3
python -m orchestrator search-check "Acme" "SunMax 5000"
python -m orchestrator run --input tests/samples/models_sample.csv --profile pv_inverter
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
from adapters.excel_exporter import ExcelExporter
from adapters.gemini_llm import GeminiLLMProvider, LLMConfigError
from adapters.http_downloader import HttpDownloader
from adapters.mock_downloader import MockDownloader
from adapters.mock_search import MockSearchProvider
from adapters.profile_loader import DEFAULT_PROFILE, ProfileError, load_profile
from adapters.schema_loader import SchemaError
from adapters.sources_loader import SourcesError, load_sources
from adapters.sqlite_job_store import SQLiteJobStore
from adapters.tavily_search import SearchCallError, SearchConfigError, TavilySearchProvider
from adapters.template_exporter import TemplateExcelExporter
from adapters.validation_rules_loader import ValidationRulesError
from agents.cleaning import CleaningAgent, CleaningConfig
from agents.download import DownloadAgent
from agents.report import ReportAgent
from agents.search import SearchAgent
from agents.sources import SourceRules
from config import DEFAULT_INPUT_CONFIG_PATH
from config.settings import Settings
from orchestrator.pipeline import (
    RESULTS_COLUMNS,
    SUMMARY_COLUMNS,
    AcquisitionPipeline,
    acquisition_rows,
    result_rows,
    summary_rows,
    template_rows,
)
from orchestrator.report import markdown, summary
from orchestrator.understanding import build_understanding
from ports.downloader import Downloader
from ports.llm import LLMProvider
from ports.search import SearchProvider

app = typer.Typer(add_completion=False, help="Datasheet acquisition pipeline (Person A).")

DEFAULT_SAMPLES = Path("tests/samples")


def _settings(data_dir: Path | None) -> Settings:
    load_dotenv(override=False)  # values go to os.environ only; never printed
    s = Settings.from_env()
    return s.model_copy(update={"data_dir": data_dir}) if data_dir else s


def _load_sources(settings: Settings) -> SourceRules | None:
    """Read official/aggregator domains; a missing file keeps the old behaviour."""
    try:
        return load_sources(settings.sources_path)
    except SourcesError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from None


def build_search(settings: Settings, samples_dir: Path) -> SearchProvider:
    """SearchProvider selection from SEARCH_PROVIDER (mock | tavily)."""
    if settings.search_provider == "mock":
        inner: SearchProvider = MockSearchProvider(samples_dir)
    elif settings.search_provider == "tavily":
        if not settings.search_api_key.get_secret_value().strip():
            raise typer.BadParameter(
                "SEARCH_PROVIDER=tavily requires SEARCH_API_KEY; set it in .env"
            )
        inner = TavilySearchProvider(api_key=settings.search_api_key)
    else:
        raise typer.BadParameter(
            f"SEARCH_PROVIDER={settings.search_provider!r} is not implemented; "
            "use 'mock' or 'tavily'"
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


def _build_llm(settings: Settings) -> LLMProvider:
    try:
        return GeminiLLMProvider.from_settings(settings)
    except LLMConfigError:
        raise typer.BadParameter(
            "Gemini requires LLM_PROVIDER=gemini, LLM_MODEL, and LLM_API_KEY. "
            "Use --no-llm to skip LLM calls.",
            param_hint="--llm",
        ) from None
    except Exception:  # Do not expose SDK initialization errors, which may include secrets.
        raise typer.BadParameter(
            "Could not initialize the Gemini client. Check the google-genai installation "
            "and Gemini settings, or use --no-llm to skip LLM calls.",
            param_hint="--llm",
        ) from None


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
    max_candidates: Annotated[
        int, typer.Option(min=1, help="Maximum candidate URLs tried per download attempt")
    ] = 6,
    out: Annotated[Path | None, typer.Option(help="Acquisition CSV path")] = None,
    llm: Annotated[bool, typer.Option("--llm/--no-llm", help="Rank with Gemini")] = False,
) -> None:
    """Clean -> search -> download, resumable. Re-running skips finished steps."""
    settings = _settings(data_dir)
    sources = _load_sources(settings)
    records = read_models(input_csv, InputConfig.load(input_config))
    cleaning = CleaningAgent(
        CleaningConfig(
            valid_until_min=date.fromisoformat(valid_until_min) if valid_until_min else None,
            valid_until_max=date.fromisoformat(valid_until_max) if valid_until_max else None,
        )
    )
    search = build_search(settings, samples_dir)
    search_agent = SearchAgent(search, llm=_build_llm(settings) if llm else None, sources=sources)
    store = SQLiteJobStore(settings.db_path)
    try:
        pipeline = AcquisitionPipeline(
            store,
            cleaning,
            search_agent,
            DownloadAgent(
                build_downloader(downloader, settings, samples_dir),
                settings.pdf_dir,
                max_candidates=max_candidates,
                sources=sources,
            ),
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


@app.command("search-check")
def search_check(
    manufacturer: Annotated[str, typer.Argument(help="Manufacturer name")],
    model: Annotated[str, typer.Argument(help="Model/type")],
    data_dir: Annotated[Path | None, typer.Option(help="Overrides DATA_DIR")] = None,
    max_results: Annotated[int, typer.Option(min=1)] = 8,
) -> None:
    """Run one real search with SEARCH_PROVIDER and print the top results.

    Uses the same cached provider as the acquisition pipeline. The API key is
    read from the environment and never printed.
    """
    settings = _settings(data_dir)
    query = f'{manufacturer} "{model}" datasheet pdf'  # same wording as SearchAgent
    try:
        provider = build_search(settings, DEFAULT_SAMPLES)
        results = provider.search(query, max_results=max_results)
    except SearchConfigError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from None
    except SearchCallError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from None

    typer.echo(f"provider: {settings.search_provider}")
    typer.echo(f"query: {query}")
    if not results:
        typer.echo("no results")
        return
    for rank, candidate in enumerate(results, 1):
        typer.echo(f"{rank}. {candidate.url}")
        typer.echo(f"   {candidate.title or '(no title)'}")


@app.command()
def run(
    input_csv: Annotated[Path, typer.Option("--input", exists=True, dir_okay=False)],
    profile: Annotated[
        str, typer.Option("--profile", help="Product profile under config/profiles/.")
    ] = DEFAULT_PROFILE,
    limit: Annotated[int | None, typer.Option(min=1, help="Only the first N models")] = None,
    data_dir: Annotated[Path | None, typer.Option(help="Overrides DATA_DIR")] = None,
    input_config: Annotated[Path, typer.Option(exists=True)] = DEFAULT_INPUT_CONFIG_PATH,
    downloader: Annotated[str, typer.Option(help="auto | mock | http")] = "auto",
    samples_dir: Annotated[Path, typer.Option(help="Mock adapters' folder")] = DEFAULT_SAMPLES,
    valid_until_min: Annotated[str | None, typer.Option(help="YYYY-MM-DD")] = None,
    valid_until_max: Annotated[str | None, typer.Option(help="YYYY-MM-DD")] = None,
    max_attempts: Annotated[int, typer.Option(min=1)] = 3,
    max_candidates: Annotated[
        int, typer.Option(min=1, help="Maximum candidate URLs tried per download attempt")
    ] = 6,
    template: Annotated[
        Path | None,
        typer.Option(
            "--template",
            exists=True,
            dir_okay=False,
            help="Wide Excel template to fill (e.g. data/modele_onduleurs.xlsx)",
        ),
    ] = None,
    llm: Annotated[
        bool, typer.Option("--llm/--no-llm", help="Extract and validate with Gemini")
    ] = True,
) -> None:
    """Full chain: clean -> search -> download -> extract -> validate, resumable."""
    settings = _settings(data_dir)
    sources = _load_sources(settings)
    records = read_models(input_csv, InputConfig.load(input_config))
    cleaning = CleaningAgent(
        CleaningConfig(
            valid_until_min=date.fromisoformat(valid_until_min) if valid_until_min else None,
            valid_until_max=date.fromisoformat(valid_until_max) if valid_until_max else None,
        )
    )
    search_agent = SearchAgent(build_search(settings, samples_dir), sources=sources)
    download_agent = DownloadAgent(
        build_downloader(downloader, settings, samples_dir),
        settings.pdf_dir,
        max_candidates=max_candidates,
        sources=sources,
    )

    extractor = validator = schema = None
    if llm:
        try:
            understanding = build_understanding(_build_llm(settings), profile=profile)
        except (ProfileError, SchemaError, ValidationRulesError) as exc:
            typer.echo(f"Error: {exc}", err=True)
            raise typer.Exit(code=1) from None
        extractor, validator, schema = (
            understanding.extractor,
            understanding.validator,
            understanding.schema,
        )

    store = SQLiteJobStore(settings.db_path)
    try:
        pipeline = AcquisitionPipeline(
            store,
            cleaning,
            search_agent,
            download_agent,
            extractor=extractor,
            validator=validator,
            max_attempts=max_attempts,
        )
        cleaned = pipeline.ingest(records, limit=limit)
        for r in cleaned.rejected:
            typer.echo(f"skipped row {r.row_number} {r.manufacturer} {r.model}: {r.reason}")
        for w in cleaned.warnings:
            typer.echo(f"warning: {w}")
        pipeline.run(only=[m.model_id for m in cleaned.models])
        _print_status(store)

        jobs = store.list_jobs()
        acquisition_path = CsvExporter().export(
            acquisition_rows(jobs), settings.data_dir / "acquisition.csv"
        )
        typer.echo(f"acquisition CSV: {acquisition_path}")
        if not llm:
            if template is not None:
                typer.echo("warning: --template needs extraction; rerun with --llm", err=True)
            typer.echo("Extraction and validation skipped (--no-llm); acquisition only.")
            return

        rows = result_rows(jobs)
        results_path = CsvExporter().export(rows, settings.data_dir / "results.csv")
        excel_path = ExcelExporter().export(
            rows,
            settings.data_dir / "results.xlsx",
            columns=RESULTS_COLUMNS,
            summary_rows=summary_rows(jobs),
            summary_columns=SUMMARY_COLUMNS,
        )
        typer.echo(f"results CSV: {results_path}")
        typer.echo(f"results Excel: {excel_path}")

        if template is not None:
            assert schema is not None
            template_out = TemplateExcelExporter().export(
                template,
                settings.data_dir / "modele_onduleurs_rempli.xlsx",
                template_rows(jobs, schema),
                evidence_rows=rows,
            )
            typer.echo(f"template Excel: {template_out}")
    finally:
        store.close()


@app.command()
def report(data_dir: Annotated[Path, typer.Option(envvar="DATA_DIR")] = Path("data")) -> None:
    """Write report.md from the existing job store, offline."""
    db = data_dir / "jobs.sqlite"
    if not db.is_file():
        raise typer.BadParameter(f"Job store not found: {db}", param_hint="--data-dir")
    store = SQLiteJobStore(db, read_only=True)
    try:
        result = ReportAgent().run(store.list_jobs())
    finally:
        store.close()
    path = data_dir / "report.md"
    path.write_text(markdown(result), encoding="utf-8")
    typer.echo(summary(result))
    typer.echo(", ".join(f"{s.value}: {n}" for s, n in result.status_counts.items()))
    typer.echo(f"Report: {path}")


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


@app.command("export-template")
def export_template(
    template: Annotated[Path, typer.Option("--template", exists=True, dir_okay=False)],
    out: Annotated[Path | None, typer.Option("--out")] = None,
    data_dir: Annotated[Path | None, typer.Option()] = None,
    profile: Annotated[str, typer.Option("--profile")] = DEFAULT_PROFILE,
) -> None:
    """Fill the wide Excel template from an existing job store (offline)."""
    settings = _settings(data_dir)
    try:
        schema, _ = load_profile(profile)
    except ProfileError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from None
    store = SQLiteJobStore(settings.db_path, read_only=True)
    try:
        jobs = store.list_jobs()
        path = TemplateExcelExporter().export(
            template,
            out or settings.data_dir / "modele_onduleurs_rempli.xlsx",
            template_rows(jobs, schema),
            evidence_rows=result_rows(jobs),
        )
    finally:
        store.close()
    typer.echo(f"template Excel: {path}")


def _print_status(store: SQLiteJobStore) -> None:
    for j in store.list_jobs():
        detail = j.data.get("pdf_path") or j.last_error or ""
        typer.echo(f"{j.status.value:<11} {j.model_id:<28} {detail}")


if __name__ == "__main__":
    app()
