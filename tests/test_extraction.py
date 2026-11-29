"""Offline tests for ExtractionAgent (uses fake LLMProvider; zero network or API keys)."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
import pytest

from adapters.pdf_reader import PyMuPDFReader
from adapters.schema_loader import load_schema
from agents.extraction import ExtractionAgent, format_pages_for_prompt
from domain.models import NA, CleanedModel, LLMResponse, PageContent
from ports import LLMProvider


class FakeLLM:
    """Offline LLMProvider returning canned JSON replies and recording prompts."""

    def __init__(self, replies: list[str], *, model: str = "fake-gemini") -> None:
        self.replies = list(replies)
        self.model = model
        self.prompts: list[str] = []
        self.schemas: list[dict | None] = []

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        json_schema: dict | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        self.prompts.append(prompt)
        self.schemas.append(json_schema)
        text = self.replies.pop(0)
        return LLMResponse(text=text, model=self.model, tokens_in=100, tokens_out=40)


def _model(manufacturer: str = "SolarCo", name: str = "Inv-5000") -> CleanedModel:
    return CleanedModel(
        model_id=f"{manufacturer.lower()}__{name.lower()}",
        manufacturer=manufacturer,
        model=name,
        source_row=1,
    )


def _make_family_pdf(dest: Path) -> Path:
    """Create a small 2-page family datasheet reproducing merged cells and headerless tables."""
    doc = pymupdf.open()

    p1 = doc.new_page(width=500, height=400)
    p1.insert_text((30, 30), "SolarCo Inv Series - Technical Data")
    # Table 1: explicit model header row with 2 models (Inv-3600, Inv-5000)
    for x in (30, 170, 220, 320, 420):
        p1.draw_line((x, 50), (x, 140))
    for y in (50, 80, 110, 140):
        p1.draw_line((30, y), (420, y))
    p1.insert_text((40, 70), "Model")
    p1.insert_text((230, 70), "Inv-3600")
    p1.insert_text((330, 70), "Inv-5000")
    p1.insert_text((40, 100), "Rated AC power")
    p1.insert_text((180, 100), "W")
    p1.insert_text((230, 100), "3,600")
    p1.insert_text((330, 100), "5,000")
    p1.insert_text((40, 130), "DC voltage range")
    p1.insert_text((180, 130), "V")
    p1.insert_text((230, 130), "65 - 550")
    p1.insert_text((330, 130), "65 - 600")

    # Table 2 on same page: no model header row, same 2 value columns + merged shared row
    for x in (30, 170, 220, 320, 420):
        p1.draw_line((x, 180), (x, 270))
    for y in (180, 210, 240, 270):
        p1.draw_line((30, y), (420, y))
    p1.insert_text((40, 200), "Grid connection")
    p1.insert_text((180, 200), "V")
    p1.insert_text((230, 200), "1~ NPE 230")
    p1.insert_text((40, 230), "Protection class")
    p1.insert_text((230, 230), "IP 66")
    p1.insert_text((330, 230), "IP 66")
    p1.insert_text((40, 260), "Max. efficiency")
    p1.insert_text((180, 260), "%")
    p1.insert_text((230, 260), "97.4")
    p1.insert_text((330, 260), "97.6")

    p2 = doc.new_page(width=500, height=400)
    p2.insert_text((30, 30), "SolarCo Inv Series - Mechanical")
    p2.insert_text((30, 60), "Weight: 15.4 kg")

    doc.save(dest)
    doc.close()
    return dest


def test_generic_table_header_inheritance_unambiguous_vs_ambiguous():
    page = PageContent(
        page=1,
        text="Model A-10 B-20",
        tables=[
            # Table 1: explicit model headers spanning 2 sub-columns per model (4 value cols)
            [
                [None, None, "A-10", None, "B-20", None],
                [None, None, "In1", "In2", "In1", "In2"],
                ["Max current", "A", "11", "12", "13", "14"],
            ],
            # Table 2: no model header, 4 value cols with merged cells & shared row -> inherits
            [
                ["Rated power", "W", "1,000", None, "2,000", None],
                ["Grid", "V", "230", None, None, None],
            ],
            # Table 3: no model header, 2 value cols (1 per model) -> inherits
            [
                ["Max efficiency", "%", "97.1", "97.5"],
            ],
            # Table 4: no model header, 3 value cols (not divisible by 2) -> unlabelled
            [
                ["Other spec", "V", "10", "20", "30"],
            ],
            # Table 5: no model header, 4 value cols but irregular sparse alignment -> unlabelled
            [
                ["Irregular", "", "a", "b", None, "c"],
            ],
        ],
    )
    rendered = format_pages_for_prompt([page])
    assert "Table 1 (model headers: A-10 | B-20):" in rendered
    assert "Table 2 (inherited model headers: A-10 | B-20):" in rendered
    assert "[shared across columns: 230]" in rendered
    assert "Table 3 (inherited model headers: A-10 | B-20):" in rendered
    assert "Table 4 (unlabelled columns):" in rendered
    assert "Table 5 (unlabelled columns):" in rendered


def test_extracts_family_pdf_with_formatted_values_and_traceability(tmp_path: Path):
    pdf = _make_family_pdf(tmp_path / "family.pdf")
    schema = load_schema()
    reply = json.dumps(
        {
            "values": [
                {
                    "field": "rated_ac_power",
                    "value": 5000,
                    "unit": "W",
                    "page": 1,
                    "snippet": "Rated AC power W 3,600 5,000",
                    "confidence": 0.95,
                },
                {
                    "field": "max_dc_voltage",
                    "value": 600,
                    "unit": "V",
                    "page": 1,
                    "snippet": "DC voltage range V 65 - 550 65 - 600",
                    "confidence": 0.92,
                },
                {
                    "field": "phases",
                    "value": 1,
                    "unit": None,
                    "page": 1,
                    "snippet": "Grid connection V 1~ NPE 230",
                    "confidence": 0.9,
                },
                {
                    "field": "ip_rating",
                    "value": "IP66",
                    "unit": None,
                    "page": 1,
                    "snippet": "Protection class IP 66",
                    "confidence": 0.98,
                },
                {
                    "field": "max_efficiency",
                    "value": 97.6,
                    "unit": "%",
                    "page": 1,
                    "snippet": "Max. efficiency % 97.4 97.6",
                    "confidence": 0.96,
                },
                {
                    "field": "weight",
                    "value": 15.4,
                    "unit": "kg",
                    "page": 2,
                    "snippet": "Weight: 15.4 kg",
                    "confidence": 0.9,
                },
            ]
        }
    )
    llm = FakeLLM([reply])
    assert isinstance(llm, LLMProvider)

    agent = ExtractionAgent(PyMuPDFReader(), llm, schema)
    res = agent.run(_model("SolarCo", "Inv-5000"), pdf)

    assert res.model_id == "solarco__inv-5000"
    assert res.source_file == str(pdf)
    assert res.values["rated_ac_power"].value == 5000
    assert res.values["max_dc_voltage"].value == 600
    assert res.values["phases"].value == 1
    assert res.values["ip_rating"].value == "IP66"
    assert res.values["max_efficiency"].value == 97.6
    assert res.values["weight"].value == 15.4
    assert res.values["weight"].page == 2
    assert res.values["euro_efficiency"].is_na
    assert res.tokens_in == 100 and res.tokens_out == 40
    assert "Table 2 (inherited model headers: Inv-3600 | Inv-5000):" in llm.prompts[0]


def test_real_quote_with_wrong_value_is_rejected_to_na(tmp_path: Path):
    pdf = _make_family_pdf(tmp_path / "family.pdf")
    schema = load_schema()
    # Every snippet really exists on page 1, but each claimed value disagrees with the quote.
    bad_values_reply = json.dumps(
        {
            "values": [
                {
                    "field": "rated_ac_power",
                    "value": 4600,  # quote only says 3,600 / 5,000
                    "unit": "W",
                    "page": 1,
                    "snippet": "Rated AC power W 3,600 5,000",
                    "confidence": 0.9,
                },
                {
                    "field": "max_dc_voltage",
                    "value": 800,  # quote says 65 - 600
                    "unit": "V",
                    "page": 1,
                    "snippet": "DC voltage range V 65 - 550 65 - 600",
                    "confidence": 0.9,
                },
                {
                    "field": "phases",
                    "value": 3,  # quote says 1~
                    "unit": None,
                    "page": 1,
                    "snippet": "Grid connection V 1~ NPE 230",
                    "confidence": 0.9,
                },
                {
                    "field": "ip_rating",
                    "value": "IP65",  # quote says IP 66
                    "unit": None,
                    "page": 1,
                    "snippet": "Protection class IP 66",
                    "confidence": 0.9,
                },
            ]
        }
    )
    agent = ExtractionAgent(PyMuPDFReader(), FakeLLM([bad_values_reply]), schema)
    res = agent.run(_model("SolarCo", "Inv-5000"), pdf)

    for field in ("rated_ac_power", "max_dc_voltage", "phases", "ip_rating"):
        assert res.values[field].value == NA
        assert res.values[field].is_na
        assert res.values[field].verified is False


def test_hallucinated_or_wrong_page_snippet_becomes_na(samples_dir: Path):
    pdf = samples_dir / "Acme_SunMax-5000.pdf"
    schema = load_schema()
    reply = json.dumps(
        {
            "values": [
                {
                    "field": "rated_ac_power",
                    "value": 5000,
                    "unit": "W",
                    "page": 1,
                    "snippet": "Rated AC power: 5000 W",
                    "confidence": 0.99,
                },
                {
                    "field": "max_dc_voltage",
                    "value": 600,
                    "unit": "V",
                    "page": 1,
                    "snippet": "Completely invented line 600 V",  # not in PDF
                    "confidence": 0.8,
                },
                {
                    "field": "max_efficiency",
                    "value": 97.6,
                    "unit": "%",
                    "page": 2,  # PDF only has 1 page
                    "snippet": "Max. efficiency: 97.6 %",
                    "confidence": 0.9,
                },
            ]
        }
    )
    agent = ExtractionAgent(PyMuPDFReader(), FakeLLM([reply]), schema)
    res = agent.run(_model("Acme", "SunMax 5000"), pdf)

    assert res.values["rated_ac_power"].value == 5000
    assert res.values["rated_ac_power"].snippet == "Rated AC power: 5000 W"
    assert res.values["max_dc_voltage"].is_na
    assert res.values["max_efficiency"].is_na


def test_retries_invalid_json_and_wrong_types_feeding_error_back(samples_dir: Path):
    pdf = samples_dir / "Volta_VT-3000.pdf"
    schema = load_schema()
    bad_json = "{not json"
    bad_type = json.dumps(
        {
            "values": [
                {
                    "field": "rated_ac_power",
                    "value": "three thousand",  # must be number
                    "page": 1,
                    "snippet": "Nennleistung AC 3000 W",
                    "confidence": 0.5,
                }
            ]
        }
    )
    valid = json.dumps(
        {
            "values": [
                {
                    "field": "rated_ac_power",
                    "value": 3000,
                    "unit": "W",
                    "page": 1,
                    "snippet": "Nennleistung AC 3000 W",
                    "confidence": 0.95,
                }
            ]
        }
    )
    llm = FakeLLM([bad_json, bad_type, valid])
    agent = ExtractionAgent(PyMuPDFReader(), llm, schema, max_retries=2)
    res = agent.run(_model("Volta", "VT-3000"), pdf)

    assert res.values["rated_ac_power"].value == 3000
    assert len(llm.prompts) == 3
    assert "Your previous answer was invalid" in llm.prompts[1]
    assert "expects number" in llm.prompts[2]
    assert res.tokens_in == 300 and res.tokens_out == 120


def test_raises_when_validation_retries_exhausted(samples_dir: Path):
    pdf = samples_dir / "Acme_SunMax-5000.pdf"
    schema = load_schema()
    agent = ExtractionAgent(PyMuPDFReader(), FakeLLM(["{bad", "{still bad"]), schema, max_retries=1)
    with pytest.raises(ValueError, match="failed validation after 2 attempts"):
        agent.run(_model("Acme", "SunMax 5000"), pdf)


@pytest.mark.skipif(not Path("data/pdfs/test.pdf").is_file(), reason="local test.pdf not present")
def test_optional_local_family_datasheet_prompt_smoke():
    schema = load_schema()
    pages = PyMuPDFReader().read_pages(Path("data/pdfs/test.pdf"))
    prompt = ExtractionAgent(PyMuPDFReader(), FakeLLM([]), schema).build_prompt(
        _model("Fronius", "Primo GEN24 5.0 Plus"), pages
    )
    assert "Table 1 (model headers: 4.6 | 5.0 | 6.0):" in prompt
    assert "Table 2 (inherited model headers: 4.6 | 5.0 | 6.0):" in prompt


def test_sublabel_table_with_wildcard_header_and_inverter_generated_tables():
    # 1. Generic sub-label table (col 0 = category, col 1 = sub-label, col 2+ = variants)
    sublabel_page = PageContent(
        page=1,
        text="Peripherals Dev-100RG Dev-100Vx",
        tables=[
            [
                ["Peripherals", None, "Dev-100RG", "Dev-100Vx", None],
                ["Flash", None, "512", "512", "1024"],
                ["SRAM", "System", "192", None, None],
                [None, "Backup", "4", None, None],
            ]
        ],
    )
    rendered_sub = format_pages_for_prompt([sublabel_page])
    assert "Table 1 (model headers: Dev-100RG | Dev-100Vx):" in rendered_sub
    assert "Dev-100Vx | Dev-100Vx" in rendered_sub

    # 2. Generated inverter tables (numeric model headers + rotated sidebar + unit column)
    inv_page = PageContent(
        page=1,
        text="Inverter 3.0 3.6 4.0",
        tables=[
            [
                [None, None, None, "Series X", None, None],
                [None, None, None, "3.0", "3.6", "4.0"],
                ["Input", "Max DC", "V", "600", "600", "600"],
            ],
            [
                ["Output", "AC rated power", "W", "3,000", "3,680", "4,000"],
                [None, "Grid", "V", "230", None, None],
            ],
        ],
    )
    rendered_inv = format_pages_for_prompt([inv_page])
    assert "Table 1 (model headers: 3.0 | 3.6 | 4.0):" in rendered_inv
    assert "Table 2 (inherited model headers: 3.0 | 3.6 | 4.0):" in rendered_inv
