"""Run ExtractionAgent + ValidationAgent on a single PDF from the command line.

Usage:
    python scripts/run_extraction.py data/pdfs/test.pdf "Fronius" "Primo GEN24 5.0" --power-w 5000
    python scripts/run_extraction.py data/pdfs/test.pdf "Fronius" "Primo GEN24 5.0" --verbose
"""

from __future__ import annotations

import logging
from collections import defaultdict
from pathlib import Path
from typing import Annotated

import typer
from dotenv import load_dotenv

from adapters.gemini_llm import GeminiLLMProvider, LLMCallError, LLMConfigError
from adapters.ocr_tesseract import TesseractOCRProvider, parse_ocr_languages
from adapters.pdf_reader import PDFReadError, PyMuPDFReader
from adapters.profile_loader import DEFAULT_PROFILE, ProfileError, load_profile
from adapters.schema_loader import SchemaError
from adapters.validation_rules_loader import ValidationRulesError
from agents.extraction import DEFAULT_MAX_CHARS, DEFAULT_MAX_PAGES, ExtractionAgent
from agents.validation import ValidationAgent
from config.settings import Settings
from domain.models import CleanedModel, Severity, ValidationIssue
from domain.naming import safe_token


def main(
    pdf_path: Annotated[Path, typer.Argument(help="Path to the datasheet PDF.")],
    manufacturer: Annotated[str, typer.Argument(help="Manufacturer name.")],
    model: Annotated[str, typer.Argument(help="Exact target model name.")],
    power_w: Annotated[
        float | None, typer.Option("--power-w", min=0, help="Simulated CSV AC power in W.")
    ] = None,
    profile: Annotated[
        str, typer.Option("--profile", help="Product profile under config/profiles/.")
    ] = DEFAULT_PROFILE,
    ocr_lang: Annotated[
        str,
        typer.Option("--ocr-lang", help="Tesseract OCR language(s), e.g. 'eng' or 'eng+deu'."),
    ] = "eng",
    max_pages: Annotated[
        int,
        typer.Option("--max-pages", min=1, help="Max pages sent to LLM for long datasheets."),
    ] = DEFAULT_MAX_PAGES,
    max_chars: Annotated[
        int,
        typer.Option("--max-chars", min=1000, help="Max prompt chars sent to LLM for long PDFs."),
    ] = DEFAULT_MAX_CHARS,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Show why each value was rejected.")
    ] = False,
) -> None:
    """Extract and validate schema fields for one model from a datasheet PDF."""
    if verbose:
        # Show DEBUG logs from ExtractionAgent so rejection reasons are visible.
        logging.basicConfig(level=logging.DEBUG, format="%(levelname)s %(name)s: %(message)s")
    mfr = manufacturer.strip()
    mdl = model.strip()
    if not mfr or not mdl:
        typer.echo("Error: manufacturer and model must be non-empty.", err=True)
        raise typer.Exit(code=1)

    load_dotenv(override=False)  # loads .env into process env without printing/reading it

    try:
        settings = Settings.from_env()
        schema, rules = load_profile(profile)
        llm = GeminiLLMProvider.from_settings(settings)
        reader = PyMuPDFReader()
        ocr_provider = TesseractOCRProvider()
        ocr = ocr_provider if ocr_provider.is_available() else None
        ocr_langs = parse_ocr_languages(ocr_lang)

        cleaned = CleanedModel(
            model_id=f"{safe_token(mfr).lower()}__{safe_token(mdl).lower()}",
            manufacturer=mfr,
            model=mdl,
            ac_power_w=power_w,
            source_row=1,
        )
        multi_value_fields = {name for name, r in rules.ranges.items() if r.allow_slash_values}
        extractor = ExtractionAgent(
            reader,
            llm,
            schema,
            ocr=ocr,
            ocr_languages=ocr_langs,
            max_pages=max_pages,
            max_chars=max_chars,
            multi_value_fields=multi_value_fields,
        )
        pages = extractor.prepare_pages(pdf_path)
        extraction = extractor.run(cleaned, pdf_path, pages=pages)
        validation = ValidationAgent(schema, rules).run(extraction, cleaned, pages)
    except (
        FileNotFoundError,
        PDFReadError,
        ProfileError,
        SchemaError,
        ValidationRulesError,
        LLMConfigError,
        LLMCallError,
        ValueError,
    ) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from None

    pages_info = (
        f"Pages sent: {', '.join(str(p) for p in extractor.last_selected_pages)} "
        f"({len(extractor.last_selected_pages)}/{extractor.last_total_pages})"
    )
    power_info = f" | CSV power: {power_w:g} W" if power_w is not None else ""
    typer.echo(
        f"Model: {mfr} {mdl} ({extraction.model_id}){power_info}\n"
        f"PDF: {extraction.source_file} | {pages_info}\n"
        f"LLM: {extraction.llm_model} | Tokens: in={extraction.tokens_in}, "
        f"out={extraction.tokens_out} | Latency: {extraction.latency_s:.2f}s\n"
    )

    doc_issues = [i for i in validation.issues if i.field is None]
    for issue in doc_issues:
        typer.echo(f"  [{issue.severity.value}] (document): {issue.reason}")
    for ocr_warn in extractor.last_ocr_warnings:
        typer.echo(f"  [WARNING] (ocr): {ocr_warn}")
    if extractor.last_page_selection_note:
        typer.echo(f"  [WARNING] (pages): {extractor.last_page_selection_note}")
    if doc_issues or extractor.last_ocr_warnings or extractor.last_page_selection_note:
        typer.echo("")

    by_field: dict[str, list[ValidationIssue]] = defaultdict(list)
    for issue in validation.issues:
        if issue.field is not None:
            by_field[issue.field].append(issue)

    for field_name in schema.field_names:
        ev = validation.result.values[field_name]
        field_issues = by_field.get(field_name, [])
        if any(i.severity is Severity.ERROR for i in field_issues):
            status = Severity.ERROR.value
        elif field_issues:
            status = Severity.WARNING.value
        else:
            status = "OK"

        if ev.is_na:
            value_part = "NA"
        else:
            unit_part = f" {ev.unit}" if ev.unit else ""
            value_part = f'{ev.value}{unit_part} [page {ev.page}] "{ev.snippet}"'

        reason_part = (
            f" | reason: {'; '.join(i.reason for i in field_issues)}" if field_issues else ""
        )
        typer.echo(f"  [{status:<7}] {field_name}: {value_part}{reason_part}")


if __name__ == "__main__":
    typer.run(main)
