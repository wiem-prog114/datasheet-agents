"""Offline and smoke tests for local page selection on long datasheets."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
import pytest

from adapters.pdf_reader import PyMuPDFReader
from adapters.profile_loader import load_profile
from agents.extraction import (
    DEFAULT_MAX_CHARS,
    DEFAULT_MAX_PAGES,
    ExtractionAgent,
    _extract_schema_keywords,
    select_pages,
)
from domain.models import NA, CleanedModel, LLMResponse
from eval.runner import export_report, run_evaluation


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
        return LLMResponse(text=self._reply, model="fake-gemini", tokens_in=80, tokens_out=30)


def _make_long_pdf(
    dest: Path,
    *,
    num_pages: int = 24,
    spec_page: int = 22,
    filler_text: str = "General mechanical outline and ordering notes. max min count rated W V.",
) -> Path:
    doc = pymupdf.open()
    for p_num in range(1, num_pages + 1):
        p = doc.new_page(width=600, height=400)
        if p_num == 1:
            p.insert_text((40, 50), "Dev-100VG Microcontroller Datasheet - Overview")
        elif p_num == 2:
            p.insert_text((40, 50), "Features and block diagram")
        elif p_num == spec_page:
            p.insert_text((40, 40), "Electrical and Memory Characteristics")
            xs = (40, 220, 360, 500)
            ys = (70, 100, 130, 160)
            for x in xs:
                p.draw_line((x, ys[0]), (x, ys[-1]))
            for y in ys:
                p.draw_line((xs[0], y), (xs[-1], y))
            p.insert_text((50, 90), "Parameter")
            p.insert_text((230, 90), "Dev-100Rx")
            p.insert_text((370, 90), "Dev-100Vx")
            p.insert_text((50, 120), "Flash memory")
            p.insert_text((230, 120), "256 KB")
            p.insert_text((370, 120), "512 KB")
            p.insert_text((50, 150), "GPIOs")
            p.insert_text((230, 150), "64")
            p.insert_text((370, 150), "82")
        else:
            p.insert_text((40, 50), f"Page {p_num}: {filler_text}")
    doc.save(dest)
    doc.close()
    return dest


def test_stopwords_and_units_excluded_from_schema_keywords():
    schema, _ = load_profile("microcontroller")
    kws = _extract_schema_keywords(schema)
    for noise in ("max", "min", "count", "rated", "w", "v", "kb", "mhz", "c"):
        assert noise not in kws
    assert "flash" in kws or "flash memory" in kws
    assert "gpio" in kws or "gpios" in kws


def test_short_pdf_sends_all_pages_without_warning(tmp_path: Path):
    schema, _ = load_profile("microcontroller")
    pdf = _make_long_pdf(tmp_path / "short.pdf", num_pages=4, spec_page=4)
    pages = PyMuPDFReader().read_pages(pdf)
    model = CleanedModel(
        model_id="st__dev-100vg",
        manufacturer="ST",
        model="Dev-100VG",
        source_row=1,
    )
    selected = select_pages(pages, model, schema, max_pages=15, max_chars=100_000)
    assert [p.page for p in selected] == [1, 2, 3, 4]


def test_long_pdf_selects_first_and_spec_pages_preserving_page_numbers(tmp_path: Path):
    schema, _ = load_profile("microcontroller")
    pdf = _make_long_pdf(tmp_path / "long.pdf", num_pages=24, spec_page=22)
    reader = PyMuPDFReader()
    model = CleanedModel(
        model_id="st__dev-100vg",
        manufacturer="ST",
        model="Dev-100VG",
        source_row=1,
    )

    all_fields = {f.name for f in schema.fields}
    reply = json.dumps(
        {
            "values": [
                {
                    "field": "flash_kb",
                    "value": 512,
                    "unit": "KB",
                    "page": 22,
                    "snippet": "Flash memory | 256 KB | 512 KB",
                    "confidence": 1.0,
                },
                {
                    "field": "gpio_count",
                    "value": 82,
                    "unit": None,
                    "page": 22,
                    "snippet": "GPIOs | 64 | 82",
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
                    for f in sorted(all_fields - {"flash_kb", "gpio_count"})
                ],
            ]
        }
    )

    llm = _FakeLLM(reply)
    agent = ExtractionAgent(reader, llm, schema, max_pages=6, max_chars=100_000, keep_first_pages=2)
    result = agent.run(model, pdf)

    # First 2 pages kept, high-scoring page 22 selected, total <= 6.
    assert len(agent.last_selected_pages) == 6
    assert 1 in agent.last_selected_pages
    assert 2 in agent.last_selected_pages
    assert 22 in agent.last_selected_pages
    assert agent.last_selected_pages == sorted(agent.last_selected_pages)
    assert agent.last_total_pages == 24
    assert agent.last_page_selection_note is not None
    assert "skipped pages" in agent.last_page_selection_note

    # Original page 22 is preserved in prompt and cited result.
    assert "=== PAGE 22 ===" in llm.prompts[0]
    assert "=== PAGE 10 ===" not in llm.prompts[0]
    assert result.values["flash_kb"].value == 512
    assert result.values["flash_kb"].page == 22
    assert result.values["gpio_count"].value == 82
    assert result.values["gpio_count"].page == 22


def test_long_pdf_triggers_on_max_chars_budget(tmp_path: Path):
    schema, _ = load_profile("microcontroller")
    # 5 pages (<= max_pages=15), each filler page > 1200 chars so max_chars=2500 triggers.
    doc = pymupdf.open()
    for p_num in range(1, 6):
        p = doc.new_page(width=600, height=800)
        if p_num == 1:
            p.insert_text((40, 50), "Dev-100VG Overview")
        elif p_num == 5:
            p.insert_text((40, 50), "Dev-100VG Flash memory 512 KB GPIOs 82")
        else:
            p.insert_textbox(
                pymupdf.Rect(40, 40, 560, 760),
                " ".join(["mechanical drawing note"] * 80),
            )
    pdf = tmp_path / "dense.pdf"
    doc.save(pdf)
    doc.close()

    pages = PyMuPDFReader().read_pages(pdf)
    model = CleanedModel(
        model_id="st__dev-100vg",
        manufacturer="ST",
        model="Dev-100VG",
        source_row=1,
    )
    selected = select_pages(pages, model, schema, max_pages=15, max_chars=2500, keep_first_pages=1)
    assert len(selected) < 5
    assert 1 in [p.page for p in selected]
    assert 5 in [p.page for p in selected]


def test_eval_report_shows_pages_sent_and_skipped_warning(tmp_path: Path):
    schema, rules = load_profile("microcontroller")
    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()
    _make_long_pdf(pdf_dir / "long_mcu.pdf", num_pages=20, spec_page=18)

    gt_csv = tmp_path / "gt.csv"
    gt_csv.write_text(
        "Fabricant;Modèle;Champ;Valeur;Unité;Fichier;Page\n"
        "ST;Dev-100VG;flash_kb;512;KB;long_mcu.pdf;18\n",
        encoding="utf-8",
    )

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
        pdf_reader=PyMuPDFReader(),
        llm=_FakeLLM(all_na),
        max_pages=5,
        max_chars=100_000,
        schema=schema,
        rules=rules,
    )
    export_report(report, out_dir)

    assert "(5/20)" in report.models[0].pages_sent
    assert "skipped pages" in report.models[0].page_selection_note
    md = (out_dir / "eval_report.md").read_text(encoding="utf-8")
    assert "## Page Selection (Long Datasheets)" in md
    assert "NA values may be due to skipped pages" in md


@pytest.mark.parametrize("filename", ["test.pdf", "test2.pdf"])
def test_existing_sample_pdfs_still_send_all_pages(filename: Path):
    pdf_path = Path("data/pdfs") / filename
    if not pdf_path.is_file():
        pytest.skip(f"{pdf_path} not present")
    schema, _ = load_profile("pv_inverter")
    pages = PyMuPDFReader().read_pages(pdf_path)
    model = CleanedModel(
        model_id="sample__model",
        manufacturer="Sample",
        model="Model",
        source_row=1,
    )
    selected = select_pages(
        pages, model, schema, max_pages=DEFAULT_MAX_PAGES, max_chars=DEFAULT_MAX_CHARS
    )
    assert [p.page for p in selected] == [p.page for p in pages]
