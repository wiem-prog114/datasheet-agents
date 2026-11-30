"""Offline tests for the minimal Streamlit UI helpers in ui/app.py."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pymupdf
from openpyxl import load_workbook

from adapters.gemini_llm import LLMCallError, LLMConfigError
from domain.models import LLMResponse
from ui.app import (
    build_results_rows,
    export_csv_bytes,
    export_excel_bytes,
    format_error_message,
    load_eval_reports,
    run_single_pdf,
)


class _FakeLLM:
    def __init__(self, payload: dict[str, object]) -> None:
        self._payload = payload

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        json_schema: dict[str, object] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        return LLMResponse(
            text=json.dumps(self._payload),
            model="fake-model",
            tokens_in=100,
            tokens_out=40,
            cached=False,
        )


def _make_pdf(path: Path, pages_text: list[str]) -> None:
    doc = pymupdf.open()
    for text in pages_text:
        page = doc.new_page()
        page.insert_text((72, 72), text)
    doc.save(path)
    doc.close()


def test_run_single_pdf_and_exports(tmp_path: Path) -> None:
    pdf_path = tmp_path / "acme_sun5000.pdf"
    _make_pdf(
        pdf_path,
        [
            "Acme Sun-5000 Inverter Datasheet\n"
            "Rated AC output power: 5000 W\n"
            "Nominal AC voltage: 220 / 230 V\n"
            "Weight: 20 kg\n"
        ],
    )
    fake_llm = _FakeLLM(
        {
            "values": [
                {
                    "field": "rated_ac_power",
                    "value": 5000,
                    "unit": "W",
                    "page": 1,
                    "snippet": "Rated AC output power: 5000 W",
                    "confidence": 0.99,
                },
                {
                    "field": "nominal_ac_voltage",
                    "value": "220/230",
                    "unit": "V",
                    "page": 1,
                    "snippet": "Nominal AC voltage: 220 / 230 V",
                    "confidence": 0.95,
                },
                {
                    "field": "weight",
                    "value": 20,
                    "unit": "kg",
                    "page": 1,
                    "snippet": "Weight: 20 kg",
                    "confidence": 0.95,
                },
            ]
        }
    )

    out = run_single_pdf(
        pdf_path,
        "Acme",
        "Sun-5000",
        profile="pv_inverter",
        power_w=5000.0,
        llm=fake_llm,
    )
    assert out.total_pages == 1
    assert out.selected_pages == [1]
    assert out.page_selection_note is None

    rows = build_results_rows(out.field_names, out.validation)
    by_field = {r["Champ"]: r for r in rows}
    assert by_field["rated_ac_power"]["Valeur"] == "5000"
    assert by_field["rated_ac_power"]["Statut"] == "OK"
    assert by_field["nominal_ac_voltage"]["Statut"] == "Avertissement"
    assert "plusieurs" in by_field["nominal_ac_voltage"]["Raison"].lower() or by_field[
        "nominal_ac_voltage"
    ]["Raison"]
    assert by_field["mppt_count"]["Valeur"] == "NA"

    csv_text = export_csv_bytes(rows).decode("utf-8-sig")
    assert "Champ;Valeur;Unité;Page;Citation;Statut;Raison" in csv_text
    assert "rated_ac_power;5000;W;1;" in csv_text
    assert "mppt_count;NA;" in csv_text

    xlsx_bytes = export_excel_bytes(rows, {"Modèle": "Sun-5000", "Pages envoyées": "1 (1/1)"})
    wb = load_workbook(io.BytesIO(xlsx_bytes))
    assert "Résultats" in wb.sheetnames
    assert "Métadonnées" in wb.sheetnames
    assert wb["Résultats"].cell(row=2, column=1).value == "rated_ac_power"


def test_long_pdf_reports_selected_pages(tmp_path: Path) -> None:
    pdf_path = tmp_path / "long.pdf"
    pages = [f"Acme Sun-5000 Page {i}" for i in range(1, 7)]
    pages[4] = "Acme Sun-5000 Rated AC output power: 5000 W"
    _make_pdf(pdf_path, pages)

    fake_llm = _FakeLLM(
        {
            "values": [
                {
                    "field": "rated_ac_power",
                    "value": 5000,
                    "unit": "W",
                    "page": 5,
                    "snippet": "Rated AC output power: 5000 W",
                    "confidence": 0.99,
                }
            ]
        }
    )
    out = run_single_pdf(
        pdf_path,
        "Acme",
        "Sun-5000",
        profile="pv_inverter",
        max_pages=3,
        llm=fake_llm,
    )
    assert out.total_pages == 6
    assert len(out.selected_pages) == 3
    assert 5 in out.selected_pages
    assert out.page_selection_note is not None


def test_load_eval_reports_and_error_messages(tmp_path: Path) -> None:
    eval_dir = tmp_path / "eval"
    eval_dir.mkdir()
    (eval_dir / "eval_report.md").write_text("# Rapport\nScore: 20/20\n", encoding="utf-8")
    (eval_dir / "eval_summary.csv").write_text("metric;value\nprecision;1.0\n", encoding="utf-8")

    reports = load_eval_reports(tmp_path)
    assert "eval" in reports
    assert "20/20" in reports["eval"]["markdown"]
    assert reports["eval"]["tables"]["eval_summary.csv"][0]["metric"] == "precision"

    err_503 = format_error_message(LLMCallError("503 UNAVAILABLE high demand"))
    assert "503" in err_503
    err_cfg = format_error_message(LLMConfigError("GEMINI_API_KEY=secret123 missing"))
    assert "secret123" not in err_cfg
    assert ".env" in err_cfg
