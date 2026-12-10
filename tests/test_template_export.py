"""Offline tests for the STEG/onduleurs wide Excel template (no network, no LLM)."""

from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook

from adapters.csv_input import InputConfig, read_models
from adapters.profile_loader import load_profile
from adapters.template_exporter import TemplateExcelExporter, read_template_headers
from agents.cleaning import CleaningAgent
from domain.jobs import JobStatus
from domain.models import JobState
from orchestrator.pipeline import template_rows

TEMPLATE = Path("data/modele_onduleurs.xlsx")
INPUT = Path("data/test_onduleurs5.csv")
INPUT_CONFIG = Path("config/input_onduleurs.yaml")


def _job(model: str, power: float, values: dict[str, object]) -> JobState:
    return JobState(
        model_id=f"afore__{model.lower()}",
        manufacturer="AFORE",
        model=model,
        status=JobStatus.VALIDATED,
        data={
            "cleaned": {
                "model_id": f"afore__{model.lower()}",
                "manufacturer": "AFORE",
                "model": model,
                "ac_power_w": power,
                "acceptance_valid_until": "2027-01-12",
                "family_key": "afore__hns",
                "source_row": 1,
            },
            "extraction": {
                "values": {
                    name: {"field": name, "value": value, "unit": None}
                    for name, value in values.items()
                }
            },
        },
    )


def test_french_input_csv_is_read_and_cleaned():
    records = read_models(INPUT, InputConfig.load(INPUT_CONFIG))
    assert [r.manufacturer for r in records] == ["SOLAX_POWER"] * 5
    assert records[0].model == "X3-FTH-80K"
    assert records[0].ac_power_raw == "80 000 W"
    assert records[0].acceptance_valid_until_raw == "12/01/2027"

    cleaned = CleaningAgent().run(records)
    assert [m.ac_power_w for m in cleaned.models] == [80000, 100000, 110000, 120000, 125000]
    assert all(str(m.acceptance_valid_until) == "2027-01-12" for m in cleaned.models)
    assert cleaned.rejected == []


def test_every_template_column_is_mapped_exactly_once():
    schema, _ = load_profile("pv_inverter")
    headers = read_template_headers(TEMPLATE)
    assert len(headers) == 25
    mapped = [spec.column for spec in schema.fields if spec.column]
    assert len(mapped) == len(set(mapped)) == 22
    assert set(headers) - set(mapped) == {"Marque", "Reference", "DateFinValidite"}

    assert schema.get("idc_max_mppt1").unit == "A"
    assert schema.get("inputs_per_mppt1").type.value == "integer"
    assert schema.get("nominal_ac_voltage").column == "TensionSortie"
    assert schema.get("max_dc_voltage").column == "VdcMax"


def test_template_rows_use_csv_identity_and_collapse_identical_mppts():
    schema, _ = load_profile("pv_inverter")
    identical = _job(
        "X3-FTH-80K",
        1000.0,
        {
            "rated_ac_power": 9999,  # the CSV power must win
            "max_dc_voltage": 500,
            "mppt_count": 2,
            "idc_max_mppt1": 12.5,
            "isc_max_mppt1": 15,
            "inputs_per_mppt1": 1,
            "idc_max_mppt2": 12.5,
            "isc_max_mppt2": 15,
            "inputs_per_mppt2": 1,
            "nominal_ac_voltage": 230,
            "max_ac_current": 5.0,
        },
    )
    different = _job(
        "HNS3000TL-1",
        3000.0,
        {
            "mppt_count": 2,
            "idc_max_mppt1": 32,
            "isc_max_mppt1": 40,
            "inputs_per_mppt1": 2,
            "idc_max_mppt2": 16,
            "isc_max_mppt2": 20,
            "inputs_per_mppt2": 1,
            "max_efficiency": "NA",
        },
    )
    rows = template_rows([identical, different], schema)

    first = rows[0]
    assert first["Marque"] == "AFORE" and first["Reference"] == "X3-FTH-80K"
    assert first["PuissanceAcW"] == 1000.0
    assert first["DateFinValidite"] == "2027-01-12"
    assert first["IdcMaxMppt1"] == 12.5
    assert "IdcMaxMppt2" not in first and "NbEntreesMppt2" not in first

    second = rows[1]
    assert second["IdcMaxMppt1"] == 32 and second["IdcMaxMppt2"] == 16
    assert second["IscMaxMppt2"] == 20
    assert "MaxEfficiency" not in second  # NA and no template column
    assert "TensionEntreeMin" not in second


def test_exporter_fills_template_headers_preserves_notice_and_evidence(tmp_path: Path):
    schema, _ = load_profile("pv_inverter")
    jobs = [
        _job("HNS2000TL-1", 2000.0, {"max_dc_voltage": 500, "mppt_count": 1}),
        _job("HNS2500TL-1", 2500.0, {"max_dc_voltage": 500, "mppt_count": 1}),
    ]
    rows = template_rows(jobs, schema)
    out = TemplateExcelExporter().export(
        TEMPLATE,
        tmp_path / "modele_onduleurs.xlsx",
        rows,
        evidence_rows=[
            {
                "model_id": "afore__hns2000tl-1",
                "field": "max_dc_voltage",
                "value": 500,
                "unit": "V",
                "page": 2,
                "snippet": "Max. DC input voltage 500 V",
                "status": "OK",
                "source_file": "AFORE_HNS2000TL-1.pdf",
            }
        ],
    )

    workbook = load_workbook(out)
    assert workbook.sheetnames == ["Onduleurs", "Notice", "Preuves"]
    sheet = workbook["Onduleurs"]
    assert [c.value for c in sheet[1]] == read_template_headers(TEMPLATE)
    assert sheet.max_row == 3
    row = {c.value: sheet.cell(row=2, column=i + 1).value for i, c in enumerate(sheet[1])}
    assert row["Marque"] == "AFORE"
    assert row["Reference"] == "HNS2000TL-1"
    assert row["PuissanceAcW"] == 2000.0
    assert row["VdcMax"] == 500
    assert row["DateFinValidite"] == "2027-01-12"
    assert row["PuissanceAcVa"] is None

    evidence = workbook["Preuves"]
    assert evidence.max_row == 2
    assert evidence.cell(row=2, column=6).value == "Max. DC input voltage 500 V"
