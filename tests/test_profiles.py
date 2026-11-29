"""Offline tests for product profiles (pv_inverter equivalence & microcontroller profile)."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pymupdf
import pytest

from adapters.pdf_reader import PyMuPDFReader
from adapters.profile_loader import ProfileError, list_profiles, load_profile
from adapters.schema_loader import load_schema
from adapters.validation_rules_loader import load_validation_rules
from agents.extraction import ExtractionAgent
from agents.validation import ValidationAgent
from domain.models import CleanedModel, ExtractedValue, ExtractionResult, LLMResponse, PageContent
from eval.runner import run_evaluation


class _FakeLLM:
    def __init__(self, reply: str) -> None:
        self.reply = reply

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        json_schema: dict | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        return LLMResponse(text=self.reply, model="fake-llm", tokens_in=80, tokens_out=30)


def _make_mcu_pdf(dest: Path) -> Path:
    doc = pymupdf.open()
    p1 = doc.new_page(width=500, height=400)
    p1.insert_text(
        (30, 40),
        (
            "STMicroelectronics STM32F407VG\n"
            "Core: ARM Cortex-M4\n"
            "Max. CPU frequency: 168 MHz\n"
            "Flash memory: 1 MB\n"
            "SRAM: 192 KB\n"
            "Operating voltage: 1.8 - 3.6 V\n"
            "General-purpose I/Os: 82\n"
            "Package: LQFP100\n"
            "Ambient temperature: -40 to +85 °C\n"
        ),
    )
    doc.save(dest)
    doc.close()
    return dest


def test_list_and_invalid_profiles(tmp_path: Path):
    profiles = list_profiles()
    assert "pv_inverter" in profiles
    assert "microcontroller" in profiles
    with pytest.raises(ProfileError, match="unknown profile"):
        load_profile("does_not_exist")
    with pytest.raises(ProfileError, match="invalid profile name"):
        load_profile("../escape")


def test_pv_inverter_profile_matches_legacy_config_and_behavior():
    prof_schema, prof_rules = load_profile("pv_inverter")
    assert prof_schema == load_schema()
    assert prof_rules == load_validation_rules()

    pages = [
        PageContent(
            page=1,
            text=(
                "Fronius Primo GEN24 5.0\n"
                "AC rated power: 5,000 W\n"
                "Grid connection: 1~ NPE 220/230\n"
                "Max. efficiency: 105 %\n"
            ),
        )
    ]
    model = CleanedModel(
        model_id="fronius__primo-gen24-5.0",
        manufacturer="Fronius",
        model="Primo GEN24 5.0",
        ac_power_w=5000.0,
        source_row=1,
    )
    res = ExtractionResult(
        model_id=model.model_id,
        source_file="dummy.pdf",
        values={
            "rated_ac_power": ExtractedValue(
                field="rated_ac_power",
                value=5000,
                unit="W",
                source_file="dummy.pdf",
                page=1,
                snippet="AC rated power: 5,000 W",
                confidence=0.95,
            ),
            "nominal_ac_voltage": ExtractedValue(
                field="nominal_ac_voltage",
                value=230,
                unit="V",
                source_file="dummy.pdf",
                page=1,
                snippet="Grid connection: 1~ NPE 220/230",
                confidence=0.9,
            ),
            "phases": ExtractedValue(
                field="phases",
                value=1,
                source_file="dummy.pdf",
                page=1,
                snippet="Grid connection: 1~ NPE 220/230",
                confidence=0.9,
            ),
            "max_efficiency": ExtractedValue(
                field="max_efficiency",
                value=105.0,
                unit="%",
                source_file="dummy.pdf",
                page=1,
                snippet="Max. efficiency: 105 %",
                confidence=0.9,
            ),
        },
    )

    legacy_out = ValidationAgent(load_schema(), load_validation_rules()).run(res, model, pages)
    profile_out = ValidationAgent(prof_schema, prof_rules).run(res, model, pages)
    assert profile_out == legacy_out


def test_microcontroller_profile_extraction_mb_to_kb_and_validation(tmp_path: Path):
    pdf = _make_mcu_pdf(tmp_path / "stm32.pdf")
    schema, rules = load_profile("microcontroller")
    assert "supply_voltage_min_v" in schema.field_names
    assert "supply_voltage_max_v" in schema.field_names

    reply = json.dumps(
        {
            "values": [
                {
                    "field": "architecture",
                    "value": "ARM Cortex-M4",
                    "page": 1,
                    "snippet": "Core: ARM Cortex-M4",
                    "confidence": 0.98,
                },
                {
                    "field": "max_clock_mhz",
                    "value": 168,
                    "unit": "MHz",
                    "page": 1,
                    "snippet": "Max. CPU frequency: 168 MHz",
                    "confidence": 0.99,
                },
                {
                    "field": "flash_kb",
                    "value": 1024,  # 1 MB == 1024 KB
                    "unit": "KB",
                    "page": 1,
                    "snippet": "Flash memory: 1 MB",
                    "confidence": 0.95,
                },
                {
                    "field": "ram_kb",
                    "value": 192,
                    "unit": "KB",
                    "page": 1,
                    "snippet": "SRAM: 192 KB",
                    "confidence": 0.98,
                },
                {
                    "field": "supply_voltage_min_v",
                    "value": 1.8,
                    "unit": "V",
                    "page": 1,
                    "snippet": "Operating voltage: 1.8 - 3.6 V",
                    "confidence": 0.96,
                },
                {
                    "field": "supply_voltage_max_v",
                    "value": 3.6,
                    "unit": "V",
                    "page": 1,
                    "snippet": "Operating voltage: 1.8 - 3.6 V",
                    "confidence": 0.96,
                },
                {
                    "field": "gpio_count",
                    "value": 82,
                    "page": 1,
                    "snippet": "General-purpose I/Os: 82",
                    "confidence": 0.95,
                },
                {
                    "field": "package",
                    "value": "LQFP100",
                    "page": 1,
                    "snippet": "Package: LQFP100",
                    "confidence": 0.99,
                },
                {
                    "field": "operating_temp_max_c",
                    "value": 85,
                    "unit": "°C",
                    "page": 1,
                    "snippet": "Ambient temperature: -40 to +85 °C",
                    "confidence": 0.95,
                },
            ]
        }
    )
    model = CleanedModel(
        model_id="stmicroelectronics__stm32f407vg",
        manufacturer="STMicroelectronics",
        model="STM32F407VG",
        source_row=1,
    )
    reader = PyMuPDFReader()
    ext = ExtractionAgent(reader, _FakeLLM(reply), schema).run(model, pdf)
    assert ext.values["flash_kb"].value == 1024
    assert ext.values["supply_voltage_min_v"].value == 1.8
    assert ext.values["supply_voltage_max_v"].value == 3.6

    val = ValidationAgent(schema, rules).run(ext, model, reader.read_pages(pdf))
    assert val.issues == []
    assert val.result.values["flash_kb"].verified is True


def test_eval_runner_supports_microcontroller_profile(tmp_path: Path):
    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()
    _make_mcu_pdf(pdf_dir / "stm32.pdf")

    gt_path = tmp_path / "gt.csv"
    with gt_path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["Fabricant", "Modèle", "Champ", "Valeur", "Unité", "Fichier", "Page"])
        w.writerow(
            ["STMicroelectronics", "STM32F407VG", "flash_kb", "1024", "KB", "stm32.pdf", "1"]
        )
        w.writerow(
            [
                "STMicroelectronics",
                "STM32F407VG",
                "supply_voltage_min_v",
                "1.8",
                "V",
                "stm32.pdf",
                "1",
            ]
        )
        w.writerow(
            [
                "STMicroelectronics",
                "STM32F407VG",
                "supply_voltage_max_v",
                "3.6",
                "V",
                "stm32.pdf",
                "1",
            ]
        )

    reply = json.dumps(
        {
            "values": [
                {
                    "field": "flash_kb",
                    "value": 1024,
                    "unit": "KB",
                    "page": 1,
                    "snippet": "Flash memory: 1 MB",
                    "confidence": 0.95,
                },
                {
                    "field": "supply_voltage_min_v",
                    "value": 1.8,
                    "unit": "V",
                    "page": 1,
                    "snippet": "Operating voltage: 1.8 - 3.6 V",
                    "confidence": 0.95,
                },
                {
                    "field": "supply_voltage_max_v",
                    "value": 3.6,
                    "unit": "V",
                    "page": 1,
                    "snippet": "Operating voltage: 1.8 - 3.6 V",
                    "confidence": 0.95,
                },
            ]
        }
    )
    out_dir = tmp_path / "out"
    report = run_evaluation(
        ground_truth_path=gt_path,
        pdf_dir=pdf_dir,
        out_dir=out_dir,
        pdf_reader=PyMuPDFReader(),
        llm=_FakeLLM(reply),
        profile="microcontroller",
    )
    assert report.overall.tp == 3
    assert report.overall.precision == 1.0
    assert report.overall.recall == 1.0
    assert (out_dir / "eval_report.md").is_file()


@pytest.mark.skipif(
    not Path("data/pdfs/stm32_20.pdf").is_file(), reason="local stm32_20.pdf not present"
)
def test_optional_local_mcu_pdf_table_headers_and_wildcard_validation():
    schema, rules = load_profile("microcontroller")
    pages = PyMuPDFReader().read_pages(Path("data/pdfs/stm32_20.pdf"))
    prompt = ExtractionAgent(PyMuPDFReader(), _FakeLLM("{}"), schema).build_prompt(
        CleanedModel(
            model_id="st__stm32f407vg",
            manufacturer="ST",
            model="STM32F407VG",
            source_row=1,
        ),
        pages[14:16],
    )
    assert "Table 1 (model headers:" in prompt
    assert "STM32F407Vx" in prompt
    assert "(unlabelled columns)" not in prompt

    # Model presence check succeeds via lowercase-x wildcard STM32F407Vx / STM32F407xx
    empty_res = ExtractionResult(
        model_id="st__stm32f407vg", source_file="data/pdfs/stm32_20.pdf", values={}
    )
    val = ValidationAgent(schema, rules).run(
        empty_res,
        CleanedModel(
            model_id="st__stm32f407vg",
            manufacturer="ST",
            model="STM32F407VG",
            source_row=1,
        ),
        pages,
    )
    assert val.issues == []
