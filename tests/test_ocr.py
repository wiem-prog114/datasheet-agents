"""Offline and Tesseract integration tests for OCR fallback."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pymupdf
import pytest

from adapters.ocr_tesseract import (
    DEFAULT_WINDOWS_TESSERACT,
    OCRError,
    TesseractOCRProvider,
    parse_ocr_languages,
    resolve_tesseract_cmd,
)
from adapters.pdf_reader import PyMuPDFReader
from adapters.profile_loader import load_profile
from agents.extraction import ExtractionAgent
from agents.validation import ValidationAgent
from domain.models import NA, CleanedModel, LLMResponse, PageContent, Severity
from eval.runner import export_report, run_evaluation
from ports import OCRProvider


class _FakeLLM:
    def __init__(self, reply: str) -> None:
        self._reply = reply
        self.prompts: list[str] = []

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        json_schema: dict | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        self.prompts.append(prompt)
        return LLMResponse(text=self._reply, model="fake-gemini", tokens_in=50, tokens_out=20)


class _FakePDFReader:
    def __init__(self, pages: list[PageContent]) -> None:
        self._pages = pages

    def page_count(self, path: Path) -> int:
        return len(self._pages)

    def read_pages(self, path: Path) -> list[PageContent]:
        return list(self._pages)


class _FakeOCR:
    def __init__(self, text_by_page: dict[int, str] | None = None, *, fail: bool = False) -> None:
        self.text_by_page = text_by_page or {}
        self.fail = fail
        self.calls: list[tuple[int, tuple[str, ...]]] = []

    def ocr_page(self, path: Path, page: int, *, languages: tuple[str, ...] = ("eng",)) -> str:
        self.calls.append((page, languages))
        if self.fail:
            raise OCRError("tesseract crashed")
        return self.text_by_page.get(page, "")


def test_tesseract_provider_satisfies_port_and_parses_languages():
    assert isinstance(TesseractOCRProvider(), OCRProvider)
    assert parse_ocr_languages(None) == ("eng",)
    assert parse_ocr_languages("") == ("eng",)
    assert parse_ocr_languages("eng+deu") == ("eng", "deu")
    assert parse_ocr_languages("eng, fra") == ("eng", "fra")


def test_resolve_tesseract_cmd_prefers_path_then_windows_fallback(tmp_path: Path):
    with patch("adapters.ocr_tesseract.shutil.which", return_value="/usr/bin/tesseract"):
        assert resolve_tesseract_cmd() == "/usr/bin/tesseract"

    with (
        patch("adapters.ocr_tesseract.shutil.which", return_value=None),
        patch.object(Path, "is_file", autospec=True) as mock_is_file,
    ):
        mock_is_file.side_effect = lambda p: p == DEFAULT_WINDOWS_TESSERACT
        assert resolve_tesseract_cmd() == str(DEFAULT_WINDOWS_TESSERACT)

    with (
        patch("adapters.ocr_tesseract.shutil.which", return_value=None),
        patch.object(Path, "is_file", return_value=False),
    ):
        assert resolve_tesseract_cmd() is None


def test_ocr_runs_only_on_empty_pages_and_validation_warns_for_ocr(tmp_path: Path):
    schema, rules = load_profile("pv_inverter")
    pages = [
        PageContent(page=1, text="Acme SunMax 5000\nMax. efficiency: 97.6 %", tables=[]),
        PageContent(page=2, text="", tables=[]),  # scanned page -> OCR should run here only
    ]
    ocr = _FakeOCR({2: "Acme SunMax 5000\nRated AC power: 5000 W"})

    all_fields = {f.name for f in schema.fields}
    reply = json.dumps(
        {
            "values": [
                {
                    "field": "rated_ac_power",
                    "value": 5000,
                    "unit": "W",
                    "page": 2,
                    "snippet": "Rated AC power: 5000 W",
                    "confidence": 0.95,
                },
                {
                    "field": "max_efficiency",
                    "value": 97.6,
                    "unit": "%",
                    "page": 1,
                    "snippet": "Max. efficiency: 97.6 %",
                    "confidence": 1.0,
                },
                *[
                    {
                        "field": f,
                        "value": NA,
                        "unit": None,
                        "page": None,
                        "snippet": None,
                        "confidence": 0.0,
                    }
                    for f in sorted(all_fields - {"rated_ac_power", "max_efficiency"})
                ],
            ]
        }
    )

    extractor = ExtractionAgent(
        _FakePDFReader(pages), _FakeLLM(reply), schema, ocr=ocr, ocr_languages=("eng", "deu")
    )
    model = CleanedModel(
        model_id="acme__sunmax-5000",
        manufacturer="Acme",
        model="SunMax 5000",
        ac_power_w=5000.0,
        source_row=1,
    )
    prepared = extractor.prepare_pages(tmp_path / "dummy.pdf")

    # OCR ran ONLY on page 2, with configured languages.
    assert ocr.calls == [(2, ("eng", "deu"))]
    assert prepared[0].is_ocr is False
    assert prepared[1].is_ocr is True
    assert extractor.last_ocr_warnings == []

    extraction = extractor.run(model, tmp_path / "dummy.pdf", pages=prepared)
    assert extraction.values["rated_ac_power"].value == 5000
    assert extraction.values["max_efficiency"].value == 97.6

    validation = ValidationAgent(schema, rules).run(extraction, model, prepared)
    ocr_warnings = [
        i
        for i in validation.issues
        if i.field == "rated_ac_power" and i.severity is Severity.WARNING and "OCR" in i.reason
    ]
    assert len(ocr_warnings) == 1
    assert not any(i.field == "max_efficiency" and "OCR" in i.reason for i in validation.issues)


def test_missing_or_failing_ocr_keeps_going_and_reports_visibly_in_eval(tmp_path: Path):
    schema, rules = load_profile("pv_inverter")
    gt_csv = tmp_path / "gt.csv"
    gt_csv.write_text(
        "Fabricant;Modèle;Champ;Valeur;Unité;Fichier;Page\n"
        "Acme;SunMax 5000;rated_ac_power;5000;W;scan.pdf;1\n",
        encoding="utf-8",
    )
    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()
    (pdf_dir / "scan.pdf").write_bytes(b"%PDF-1.4\n")

    pages = [PageContent(page=1, text="", tables=[])]
    all_na = json.dumps(
        {
            "values": [
                {
                    "field": f.name,
                    "value": NA,
                    "unit": None,
                    "page": None,
                    "snippet": None,
                    "confidence": 0.0,
                }
                for f in schema.fields
            ]
        }
    )

    out_dir = tmp_path / "eval_out"
    report = run_evaluation(
        ground_truth_path=gt_csv,
        pdf_dir=pdf_dir,
        out_dir=out_dir,
        pdf_reader=_FakePDFReader(pages),
        llm=_FakeLLM(all_na),
        ocr=_FakeOCR(fail=True),
        schema=schema,
        rules=rules,
    )
    export_report(report, out_dir)

    assert report.succeeded_models == 1
    assert report.models[0].ocr_warnings == 1
    assert "OCR failed" in report.models[0].ocr_notes
    md = (out_dir / "eval_report.md").read_text(encoding="utf-8")
    assert "## OCR Warnings" in md
    assert "OCR failed" in md


def _make_image_only_pdf(dest: Path, text_lines: list[str]) -> Path:
    """Render text to a PNG pixmap and embed it into a PDF with zero text layer."""
    src = pymupdf.open()
    src_page = src.new_page(width=800, height=300)
    y = 70
    for line in text_lines:
        src_page.insert_text((50, y), line, fontsize=24)
        y += 50
    pix = src_page.get_pixmap(dpi=200)
    img_bytes = pix.tobytes("png")
    src.close()

    img_doc = pymupdf.open()
    page = img_doc.new_page(width=800, height=300)
    page.insert_image(page.rect, stream=img_bytes)
    img_doc.save(dest)
    img_doc.close()
    return dest


@pytest.mark.skipif(
    not TesseractOCRProvider().is_available(),
    reason="Tesseract binary not installed",
)
def test_real_tesseract_reads_image_only_pdf(tmp_path: Path):
    pdf = _make_image_only_pdf(
        tmp_path / "scanned.pdf",
        ["Acme SunMax 5000", "Rated AC power: 5000 W"],
    )
    reader = PyMuPDFReader()
    raw_pages = reader.read_pages(pdf)
    assert len(raw_pages) == 1
    assert raw_pages[0].text == ""

    ocr = TesseractOCRProvider()
    recognized = ocr.ocr_page(pdf, 1, languages=("eng",))
    assert "5000" in recognized
    assert "SunMax" in recognized or "Acme" in recognized


def test_unimportable_pytesseract_makes_ocr_unavailable_not_a_crash(tmp_path: Path):
    """A blocked pandas DLL inside pytesseract must not break importers of the adapter."""
    from adapters.ocr_tesseract import OCRError, TesseractOCRProvider

    provider = TesseractOCRProvider(tesseract_cmd=sys.executable)  # any existing file
    blocked = OCRError("pytesseract could not be imported: DLL load failed")
    with patch("adapters.ocr_tesseract.load_pytesseract", side_effect=blocked):
        assert provider.is_available() is False
        pdf = tmp_path / "one.pdf"
        doc = pymupdf.open()
        doc.new_page()
        doc.save(pdf)
        doc.close()
        with pytest.raises(OCRError, match="could not be imported"):
            provider.ocr_page(pdf, 1)
