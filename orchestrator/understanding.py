"""Shared wiring for the understanding half of the chain (extraction + validation).

The CLI and ``scripts/run_extraction.py`` both use this factory so profile loading,
OCR fallback setup and agent construction live in one place. Agents stay port-only:
the concrete adapters are injected here.
"""

from __future__ import annotations

from dataclasses import dataclass

from adapters.ocr_tesseract import TesseractOCRProvider
from adapters.pdf_reader import PyMuPDFReader
from adapters.profile_loader import DEFAULT_PROFILE, load_profile
from agents.extraction import DEFAULT_MAX_CHARS, DEFAULT_MAX_PAGES, ExtractionAgent
from agents.validation import ValidationAgent, ValidationRules
from domain.schema import ExtractionSchema
from ports.llm import LLMProvider
from ports.ocr import OCRProvider
from ports.pdf_reader import PDFReader


@dataclass(frozen=True)
class Understanding:
    """The extraction/validation agents built for one product profile."""

    extractor: ExtractionAgent
    validator: ValidationAgent
    schema: ExtractionSchema
    rules: ValidationRules


def build_understanding(
    llm: LLMProvider,
    *,
    profile: str = DEFAULT_PROFILE,
    pdf_reader: PDFReader | None = None,
    ocr: OCRProvider | None = None,
    ocr_languages: tuple[str, ...] = ("eng",),
    max_pages: int = DEFAULT_MAX_PAGES,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> Understanding:
    """Build extraction and validation agents with the same wiring as the CLI script.

    ``pdf_reader`` and ``ocr`` are injectable for offline tests. When ``ocr`` is
    omitted, Tesseract is used only if its executable is available.
    """
    schema, rules = load_profile(profile)
    reader = pdf_reader or PyMuPDFReader()
    if ocr is None:
        ocr_provider = TesseractOCRProvider()
        ocr = ocr_provider if ocr_provider.is_available() else None
    multi_value_fields = {name for name, rule in rules.ranges.items() if rule.allow_slash_values}
    extractor = ExtractionAgent(
        reader,
        llm,
        schema,
        ocr=ocr,
        ocr_languages=ocr_languages,
        max_pages=max_pages,
        max_chars=max_chars,
        multi_value_fields=multi_value_fields,
    )
    return Understanding(
        extractor=extractor,
        validator=ValidationAgent(schema, rules),
        schema=schema,
        rules=rules,
    )
