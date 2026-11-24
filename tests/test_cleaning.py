from datetime import date

import pytest

from agents.cleaning import (
    CleaningAgent,
    CleaningConfig,
    family_key,
    make_model_id,
    parse_date,
    parse_power_w,
)
from domain import ModelRecord


@pytest.mark.parametrize(
    ("raw", "watts"),
    [
        ("5 kW", 5000.0),
        ("3000 W", 3000.0),
        ("4000", 4000.0),
        ("2.5kw", 2500.0),
        ("0,1 MW", 100000.0),
        # Regression: apparent power is never converted to W (no power factor known).
        ("1,5 kVA", None),
        ("5000 VA", None),
        ("2 MVA", None),
        ("", None),
        (None, None),
        ("five kW", None),
        ("5 HP", None),
    ],
)
def test_parse_power(raw, watts):
    assert parse_power_w(raw) == watts


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("31.12.2026", date(2026, 12, 31)),
        ("2027-06-30", date(2027, 6, 30)),
        ("31/12/2025", date(2025, 12, 31)),
        ("1-2-2026", date(2026, 2, 1)),
        ("31.02.2026", None),
        ("soon", None),
        (None, None),
    ],
)
def test_parse_date(raw, expected):
    assert parse_date(raw) == expected


def test_ids_and_families():
    assert make_model_id(" ACME  Corp ", "SunMax 5000/A") == "acme-corp__sunmax-5000-a"
    assert family_key("Volta", "VT-3000") == family_key("Volta", "VT-4000") == "volta__vt"
    assert family_key("Acme", "SunMax 5000") == "acme__sunmax"
    assert family_key("Acme", "Primo") == "acme__primo"


def _rec(n, man, model, power=None, until=None):
    return ModelRecord(
        row_number=n,
        manufacturer=man,
        model=model,
        ac_power_raw=power,
        acceptance_valid_until_raw=until,
    )


def test_agent_normalizes_dedups_and_warns():
    out = CleaningAgent().run(
        [
            _rec(1, "  Acme ", "SunMax   5000", "5 kW", "31.12.2026"),
            _rec(2, "acme", "sunmax 5000", "5 kW"),  # duplicate after normalization
            _rec(3, "Volta", "VT-3000", "lots", "tomorrow"),
        ]
    )
    [a, v] = out.models
    assert (a.manufacturer, a.model, a.ac_power_w) == ("Acme", "SunMax 5000", 5000.0)
    assert a.acceptance_valid_until == date(2026, 12, 31) and a.source_row == 1
    assert v.ac_power_w is None and v.acceptance_valid_until is None
    assert [r.reason for r in out.rejected] == ["duplicate model"]
    assert len(out.warnings) == 2


def test_apparent_power_left_missing_with_warning():
    out = CleaningAgent().run(
        [
            _rec(1, "Nobody", "Ghost 1", "1,5 kVA"),
            _rec(2, "Acme", "X 5", "5 kW"),
            _rec(3, "Acme", "Y 9", "lots"),
        ]
    )
    ghost, x, y = out.models
    assert ghost.ac_power_w is None  # existing "missing" representation
    assert x.ac_power_w == 5000.0 and y.ac_power_w is None
    assert len(out.warnings) == 2
    assert "row 1" in out.warnings[0] and "apparent power" in out.warnings[0]
    assert "power factor" in out.warnings[0] and "'1,5 kVA'" in out.warnings[0]
    assert "unparsable" in out.warnings[1]


def test_acceptance_date_window():
    recs = [
        _rec(1, "A", "old", until="31.12.2025"),
        _rec(2, "A", "ok", until="31.12.2026"),
        _rec(3, "A", "late", until="2027-06-30"),
        _rec(4, "A", "nodate"),
    ]
    cfg = CleaningConfig(valid_until_min=date(2026, 1, 1), valid_until_max=date(2026, 12, 31))
    out = CleaningAgent(cfg).run(recs)
    assert [m.model for m in out.models] == ["ok", "nodate"]
    assert {r.model for r in out.rejected} == {"old", "late"}
    strict = CleaningAgent(cfg.model_copy(update={"keep_missing_date": False})).run(recs)
    assert [m.model for m in strict.models] == ["ok"]
