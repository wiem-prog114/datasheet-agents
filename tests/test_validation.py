"""Offline tests for ValidationAgent and YAML validation rules (zero LLM/network calls)."""

from __future__ import annotations

from pathlib import Path

import pytest

from adapters.profile_loader import load_profile
from adapters.schema_loader import load_schema
from adapters.validation_rules_loader import ValidationRulesError, load_validation_rules
from agents.validation import CSVCrosscheckRule, ValidationAgent, ValidationRules
from domain.models import (
    NA,
    CleanedModel,
    ExtractedValue,
    ExtractionResult,
    PageContent,
    Severity,
)


def _model(
    manufacturer: str = "Fronius",
    name: str = "Primo GEN24 5.0",
    ac_power_w: float | None = 5000.0,
) -> CleanedModel:
    return CleanedModel(
        model_id="test__model",
        manufacturer=manufacturer,
        model=name,
        ac_power_w=ac_power_w,
        source_row=1,
    )


def _ev(
    field: str,
    value: str | int | float | bool,
    *,
    unit: str | None = None,
    page: int = 1,
    snippet: str = "dummy",
) -> ExtractedValue:
    return ExtractedValue(
        field=field,
        value=value,
        unit=unit,
        source_file="dummy.pdf",
        page=page,
        snippet=snippet,
        confidence=0.95,
        verified=False,
    )


def test_loads_default_validation_rules_and_rejects_bad_file(tmp_path: Path):
    rules = load_validation_rules()
    assert rules.power_tolerance == 0.05
    assert rules.ranges["max_efficiency"].min == 50
    assert rules.ranges["max_efficiency"].max == 100

    with pytest.raises(ValidationRulesError, match="not found"):
        load_validation_rules(tmp_path / "missing.yaml")

    bad = tmp_path / "bad.yaml"
    bad.write_text("- not a mapping\n", encoding="utf-8")
    with pytest.raises(ValidationRulesError, match="mapping"):
        load_validation_rules(bad)


def test_verifies_valid_quotes_and_rejects_invalid_or_unsupported_to_na():
    schema = load_schema()
    pages = [
        PageContent(
            page=1,
            text=(
                "Primo GEN24 5.0\nRated AC power: 5,000 W\nMax. efficiency: 97.6 %\nWeight: 15.4 kg"
            ),
        )
    ]
    res = ExtractionResult(
        model_id="test__model",
        source_file="dummy.pdf",
        values={
            "rated_ac_power": _ev(
                "rated_ac_power", 5000, unit="W", snippet="Rated AC power: 5,000 W"
            ),
            "max_dc_voltage": _ev("max_dc_voltage", 600, unit="V", snippet="Invented 600 V line"),
            "max_efficiency": _ev(
                "max_efficiency",
                99.9,  # real quote says 97.6, not 99.9
                unit="%",
                snippet="Max. efficiency: 97.6 %",
            ),
            "weight": _ev("weight", 15.4, unit="kg", page=2, snippet="Weight: 15.4 kg"),
        },
    )
    out = ValidationAgent(schema, load_validation_rules()).run(res, _model(), pages)

    assert out.result.values["rated_ac_power"].value == 5000
    assert out.result.values["rated_ac_power"].verified is True

    for bad_field in ("max_dc_voltage", "max_efficiency", "weight"):
        assert out.result.values[bad_field].value == NA
        assert out.result.values[bad_field].verified is False

    err_fields = {i.field for i in out.issues if i.severity is Severity.ERROR}
    assert err_fields == {"max_dc_voltage", "max_efficiency", "weight"}


def test_csv_power_crosscheck_with_unit_conversion_tolerance_and_none():
    schema = load_schema()
    rules = ValidationRules(
        power_tolerance=0.05,
        csv_crosschecks=(
            CSVCrosscheckRule(field="rated_ac_power", model_attr="ac_power_w", unit="W"),
        ),
    )
    pages = [PageContent(page=1, text="Primo GEN24 5.0\nAC power: 5.0 kW")]

    # 5.0 kW == 5000 W -> within tolerance, no warning
    ok_res = ExtractionResult(
        model_id="test__model",
        source_file="dummy.pdf",
        values={
            "rated_ac_power": _ev("rated_ac_power", 5.0, unit="kW", snippet="AC power: 5.0 kW")
        },
    )
    ok_out = ValidationAgent(schema, rules).run(ok_res, _model(ac_power_w=5000.0), pages)
    assert ok_out.issues == []

    # Out of tolerance: 5.0 kW (5000 W) vs 4000 W CSV -> WARNING
    mismatch_out = ValidationAgent(schema, rules).run(ok_res, _model(ac_power_w=4000.0), pages)
    assert len(mismatch_out.issues) == 1
    assert mismatch_out.issues[0].severity is Severity.WARNING
    assert mismatch_out.issues[0].field == "rated_ac_power"

    # VA/kVA row (ac_power_w=None) -> skips CSV power check without inventing a power factor
    none_out = ValidationAgent(schema, rules).run(ok_res, _model(ac_power_w=None), pages)
    assert none_out.issues == []


def test_plausible_ranges_from_config_flag_outliers():
    schema = load_schema()
    rules = load_validation_rules()
    pages = [
        PageContent(
            page=1,
            text="Primo GEN24 5.0\nMax. efficiency: 105 %\nWeight: 0.1 kg",
        )
    ]
    res = ExtractionResult(
        model_id="test__model",
        source_file="dummy.pdf",
        values={
            "max_efficiency": _ev(
                "max_efficiency", 105.0, unit="%", snippet="Max. efficiency: 105 %"
            ),
            "weight": _ev("weight", 0.1, unit="kg", snippet="Weight: 0.1 kg"),
        },
    )
    out = ValidationAgent(schema, rules).run(res, _model(ac_power_w=None), pages)
    warn_fields = {i.field for i in out.issues if i.severity is Severity.WARNING}
    assert warn_fields == {"max_efficiency", "weight"}


def test_model_presence_allows_split_tokens_and_flags_missing_tokens():
    schema = load_schema()
    # "Primo GEN24" on page 1, "5.0" on page 2, plus "15.0" which must not match "5.0".
    pages = [
        PageContent(page=1, text="Fronius Primo GEN24 Plus family"),
        PageContent(page=2, text="Models: 4.6 | 5.0 | 6.0 | 15.0"),
    ]
    res = ExtractionResult(model_id="test__model", source_file="dummy.pdf", values={})
    agent = ValidationAgent(schema, load_validation_rules())

    found_out = agent.run(res, _model(name="Primo GEN24 5.0", ac_power_w=None), pages)
    assert found_out.issues == []

    missing_out = agent.run(res, _model(name="Primo GEN24 8.0", ac_power_w=None), pages)
    assert len(missing_out.issues) == 1
    assert missing_out.issues[0].severity is Severity.WARNING
    assert missing_out.issues[0].field is None
    assert "8.0" in missing_out.issues[0].reason


def test_multicolumn_check_ignores_identical_ranges_and_paired_values():
    schema = load_schema()
    rules = load_validation_rules()
    pages = [
        PageContent(
            page=1,
            text=(
                "Primo GEN24 5.0\n"
                "DC input voltage range V 65 - 600 65 - 600 65 - 600\n"
                "Weight (inverter/with packaging) kg 15.4/19 15.4/19 15.4/19\n"
                "Euro. efficiency % 97.2 97.2 97.1"
            ),
            tables=[
                [
                    [None, None, "4.6", "5.0", "6.0"],
                    ["DC input voltage range", "V", "65 - 600", "65 - 600", "65 - 600"],
                    ["Weight (inverter/with packaging)", "kg", "15.4/19", "15.4/19", "15.4/19"],
                    ["Euro. efficiency", "%", "97.2", "97.2", "97.1"],
                ]
            ],
        ),
        # Plain-text-only page (no pdfplumber tables) with identical ranges and paired values.
        PageContent(
            page=2,
            text=(
                "DC voltage V 65 - 600 | 65 - 600 | 65 - 600\nWeight kg 15.4/19 | 15.4/19 | 15.4/19"
            ),
            tables=[],
        ),
    ]
    res = ExtractionResult(
        model_id="test__model",
        source_file="dummy.pdf",
        values={
            "max_dc_voltage": _ev(
                "max_dc_voltage",
                600,
                unit="V",
                page=1,
                snippet="DC input voltage range V 65 - 600 65 - 600 65 - 600",
            ),
            "weight": _ev(
                "weight",
                15.4,
                unit="kg",
                page=1,
                snippet="Weight (inverter/with packaging) kg 15.4/19 15.4/19 15.4/19",
            ),
            "euro_efficiency": _ev(
                "euro_efficiency",
                97.2,
                unit="%",
                page=1,
                snippet="Euro. efficiency % 97.2 97.2 97.1",
            ),
        },
    )
    out = ValidationAgent(schema, rules).run(res, _model(ac_power_w=None), pages)
    assert [i.field for i in out.issues] == ["euro_efficiency"]
    assert "different values across columns" in out.issues[0].reason

    # Also verify plain-text-only page (no tables) does not flag identical ranges or slash pairs.
    plain_res = ExtractionResult(
        model_id="test__model",
        source_file="dummy.pdf",
        values={
            "max_dc_voltage": _ev(
                "max_dc_voltage",
                600,
                unit="V",
                page=2,
                snippet="DC voltage V 65 - 600 | 65 - 600 | 65 - 600",
            ),
            "weight": _ev(
                "weight",
                15.4,
                unit="kg",
                page=2,
                snippet="Weight kg 15.4/19 | 15.4/19 | 15.4/19",
            ),
        },
    )
    plain_out = ValidationAgent(schema, rules).run(plain_res, _model(ac_power_w=None), pages)
    assert plain_out.issues == []


def test_rated_ac_power_skips_multicolumn_warning_when_csv_power_matches():
    schema = load_schema()
    rules = load_validation_rules()
    pages = [
        PageContent(
            page=1,
            text="Primo GEN24 5.0\nAC rated power (Pac,r) W 4,600 5,000 6,000",
            tables=[
                [
                    [None, None, "4.6", "5.0", "6.0"],
                    ["AC rated power (Pac,r)", "W", "4,600", "5,000", "6,000"],
                ]
            ],
        )
    ]
    res = ExtractionResult(
        model_id="test__model",
        source_file="dummy.pdf",
        values={
            "rated_ac_power": _ev(
                "rated_ac_power",
                5000,
                unit="W",
                snippet="AC rated power (Pac,r) W 4,600 5,000 6,000",
            )
        },
    )
    agent = ValidationAgent(schema, rules)

    # Matches CSV ac_power_w=5000 -> no multi-column warning for rated_ac_power
    matched_out = agent.run(res, _model(ac_power_w=5000.0), pages)
    assert matched_out.issues == []

    # Without CSV power (ac_power_w=None) -> multi-column warning IS emitted
    unmatched_out = agent.run(res, _model(ac_power_w=None), pages)
    assert len(unmatched_out.issues) == 1
    assert unmatched_out.issues[0].field == "rated_ac_power"
    assert "different values across columns" in unmatched_out.issues[0].reason


def test_nominal_ac_voltage_flags_dual_voltage_source():
    schema = load_schema()
    rules = load_validation_rules()
    pages = [
        PageContent(
            page=1,
            text="Primo GEN24 5.0\nGrid connection (Uac,r) V 1~ NPE 220/230 (+20%/-30%)",
            tables=[
                [
                    [None, None, "4.6", "5.0", "6.0"],
                    ["Grid connection (Uac,r)", "V", "1~ NPE 220/230 (+20%/-30%)", None, None],
                ]
            ],
        )
    ]
    res = ExtractionResult(
        model_id="test__model",
        source_file="dummy.pdf",
        values={
            "nominal_ac_voltage": _ev(
                "nominal_ac_voltage",
                230,
                unit="V",
                snippet="Grid connection (Uac,r) V 1~ NPE 220/230 (+20%/-30%)",
            )
        },
    )
    out = ValidationAgent(schema, rules).run(res, _model(ac_power_w=None), pages)
    assert len(out.issues) == 1
    assert out.issues[0].severity is Severity.WARNING
    assert out.issues[0].field == "nominal_ac_voltage"
    assert "220/230" in out.issues[0].reason


def test_lowercase_x_wildcard_matching_and_case_sensitivity():
    schema = load_schema()
    rules = ValidationRules()
    agent = ValidationAgent(schema, rules)
    res = ExtractionResult(model_id="test__model", source_file="dummy.pdf", values={})

    # Lowercase 'x' matches 1 char: Dev-100Vx -> Dev-100VG
    ok_pages = [PageContent(page=1, text="Features for Dev-100Vx and Dev-100xx")]
    assert agent.run(res, _model(name="Dev-100VG", ac_power_w=None), ok_pages).issues == []

    # Too many chars (Dev-100VGT vs Dev-100Vx) -> missing token warning
    too_long = agent.run(res, _model(name="Dev-100VGT", ac_power_w=None), ok_pages)
    assert len(too_long.issues) == 1 and too_long.issues[0].field is None

    # Uppercase 'X' is NOT a wildcard: Dev-100VX does not match Dev-100VG
    upper_pages = [PageContent(page=1, text="Features for Dev-100VX")]
    upper_out = agent.run(res, _model(name="Dev-100VG", ac_power_w=None), upper_pages)
    assert len(upper_out.issues) == 1 and upper_out.issues[0].field is None


def test_unit_bearing_range_no_multicolumn_warning_and_family_qualifier_warning():
    schema = load_schema()
    rules = ValidationRules(family_qualifier_words=("up to", "family"))
    pages = [
        PageContent(
            page=1,
            text=("Dev-100VG\nOperating voltage: 1.8 V to 3.6 V\nFrequency: up to 168 MHz\n"),
        )
    ]
    res = ExtractionResult(
        model_id="test__model",
        source_file="dummy.pdf",
        values={
            "nominal_ac_voltage": _ev(
                "nominal_ac_voltage", 1.8, unit="V", snippet="Operating voltage: 1.8 V to 3.6 V"
            ),
            "rated_ac_power": _ev(
                "rated_ac_power", 168, unit="W", snippet="Frequency: up to 168 MHz"
            ),
        },
    )
    out = ValidationAgent(schema, rules).run(res, _model(name="Dev-100VG", ac_power_w=None), pages)
    assert [i.field for i in out.issues] == ["rated_ac_power"]
    assert "up to" in out.issues[0].reason


def test_wildcard_subcolumns_with_two_values_emit_warning():
    schema = load_schema()
    rules = ValidationRules()
    pages = [
        PageContent(
            page=1,
            text="Dev-100VG\nFlash: 512 1024",
            tables=[
                [
                    ["Peripherals", None, "Dev-100Vx", None],
                    ["Flash", None, "512", "1024"],
                ]
            ],
        )
    ]
    res = ExtractionResult(
        model_id="test__model",
        source_file="dummy.pdf",
        values={"rated_ac_power": _ev("rated_ac_power", 1024, unit="W", snippet="Flash 512 1024")},
    )
    out = ValidationAgent(schema, rules).run(res, _model(name="Dev-100VG", ac_power_w=None), pages)
    assert len(out.issues) == 1
    assert out.issues[0].severity is Severity.WARNING
    assert "different values across columns" in out.issues[0].reason


def test_slash_multi_value_keeps_manual_review_warning_and_checks_range():
    schema, rules = load_profile("pv_inverter")
    assert rules.ranges["nominal_ac_voltage"].allow_slash_values is True
    pages = [
        PageContent(
            page=1,
            text="Inv-5000\nGrid connection: 1~ NPE 220/230/240 V",
        )
    ]
    res = ExtractionResult(
        model_id="test__model",
        source_file="dummy.pdf",
        values={
            "nominal_ac_voltage": _ev(
                "nominal_ac_voltage",
                "220/230/240",
                unit="V",
                snippet="Grid connection: 1~ NPE 220/230/240 V",
            )
        },
    )
    out = ValidationAgent(schema, rules).run(res, _model(ac_power_w=None), pages)
    assert out.result.values["nominal_ac_voltage"].value == "220/230/240"
    assert any(
        i.field == "nominal_ac_voltage"
        and i.severity is Severity.WARNING
        and "slash-separated" in i.reason
        for i in out.issues
    )
