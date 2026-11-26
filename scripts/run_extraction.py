"""Run ExtractionAgent on a single PDF from the command line.

Usage:
    python scripts/run_extraction.py data/pdfs/test.pdf "Fronius" "Primo GEN24 5.0"
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from dotenv import load_dotenv

from adapters.gemini_llm import GeminiLLMProvider, LLMCallError, LLMConfigError
from adapters.pdf_reader import PDFReadError, PyMuPDFReader
from adapters.schema_loader import SchemaError, load_schema
from agents.extraction import ExtractionAgent
from config.settings import Settings
from domain.models import CleanedModel
from domain.naming import safe_token


def main(
    pdf_path: Annotated[Path, typer.Argument(help="Path to the datasheet PDF.")],
    manufacturer: Annotated[str, typer.Argument(help="Manufacturer name.")],
    model: Annotated[str, typer.Argument(help="Exact target model name.")],
) -> None:
    """Extract schema fields for one model from a datasheet PDF."""
    mfr = manufacturer.strip()
    mdl = model.strip()
    if not mfr or not mdl:
        typer.echo("Error: manufacturer and model must be non-empty.", err=True)
        raise typer.Exit(code=1)

    load_dotenv(override=False)  # loads .env into process env without printing/reading it

    try:
        settings = Settings.from_env()
        schema = load_schema()
        llm = GeminiLLMProvider.from_settings(settings)
        reader = PyMuPDFReader()
        agent = ExtractionAgent(reader, llm, schema)

        cleaned = CleanedModel(
            model_id=f"{safe_token(mfr).lower()}__{safe_token(mdl).lower()}",
            manufacturer=mfr,
            model=mdl,
            source_row=1,
        )
        result = agent.run(cleaned, pdf_path)
    except (
        FileNotFoundError,
        PDFReadError,
        SchemaError,
        LLMConfigError,
        LLMCallError,
        ValueError,
    ) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from None

    typer.echo(
        f"Model: {mfr} {mdl} ({result.model_id}) | PDF: {result.source_file}\n"
        f"LLM: {result.llm_model} | Tokens: in={result.tokens_in}, out={result.tokens_out} | "
        f"Latency: {result.latency_s:.2f}s\n"
    )
    for field_name in schema.field_names:
        ev = result.values[field_name]
        if ev.is_na:
            typer.echo(f"  {field_name}: NA")
            continue
        unit_part = f" {ev.unit}" if ev.unit else ""
        typer.echo(f'  {field_name}: {ev.value}{unit_part} [page {ev.page}] "{ev.snippet}"')


if __name__ == "__main__":
    typer.run(main)
