"""CleaningAgent (Person A) — deterministic, NO LLM.

Turns raw CSV rows into CleanedModel objects:
- normalizes names and builds a stable model_id,
- parses AC power to watts (W / kW / MW / VA / kVA, decimal comma),
- parses acceptance dates (ISO, dd.mm.yyyy, dd/mm/yyyy, dd-mm-yyyy),
- assigns a family_key (models of one series may share one datasheet),
- applies an optional acceptance-date window and drops duplicate models.
Every dropped row is reported with a reason; nothing is silently lost.
"""

from __future__ import annotations

import re
from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from domain.models import CleanedModel, ModelRecord


class CleaningConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    valid_until_min: date | None = Field(
        default=None, description="Drop models whose acceptance ends before this date"
    )
    valid_until_max: date | None = Field(
        default=None, description="Drop models whose acceptance ends after this date"
    )
    keep_missing_date: bool = Field(
        default=True, description="Keep rows without a parsable date when a window is set"
    )


class RejectedRow(BaseModel):
    model_config = ConfigDict(frozen=True)

    row_number: int
    manufacturer: str
    model: str
    reason: str


class CleaningOutput(BaseModel):
    model_config = ConfigDict(frozen=True)

    models: list[CleanedModel]
    rejected: list[RejectedRow] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


_UNIT_FACTORS = {"w": 1.0, "kw": 1e3, "mw": 1e6, "va": 1.0, "kva": 1e3, "mva": 1e6}
_POWER_RE = re.compile(r"^\s*([0-9]+(?:[.,][0-9]+)?)\s*([a-zA-Z]*)\s*$")
_DATE_PATTERNS = (
    (re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$"), ("y", "m", "d")),
    (re.compile(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$"), ("d", "m", "y")),  # European
)


def normalize_name(text: str) -> str:
    """Trim and collapse internal whitespace; case is preserved."""
    return re.sub(r"\s+", " ", text).strip()


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "x"


def make_model_id(manufacturer: str, model: str) -> str:
    return f"{slug(manufacturer)}__{slug(model)}"


def parse_power_w(raw: str | None) -> float | None:
    """'5 kW' -> 5000.0; '1,5 kVA' -> 1500.0; bare number = watts. None if unparsable.

    VA is treated as W (cos phi = 1), the usual convention for inverter ratings.
    """
    if not raw:
        return None
    m = _POWER_RE.match(raw.replace(" ", " "))
    if not m:
        return None
    number = float(m.group(1).replace(",", "."))
    unit = m.group(2).lower() or "w"
    factor = _UNIT_FACTORS.get(unit)
    return None if factor is None else number * factor


def parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    text = raw.strip()
    for pattern, order in _DATE_PATTERNS:
        m = pattern.match(text)
        if m:
            parts = dict(zip(order, (int(g) for g in m.groups()), strict=True))
            try:
                return date(parts["y"], parts["m"], parts["d"])
            except ValueError:
                return None
    return None


def family_key(manufacturer: str, model: str) -> str:
    """Series key: the model name without its trailing rating number.

    'VT-3000' and 'VT-4000' -> 'volta__vt'. A model without a trailing number is its
    own family. Phase 2 uses this to share one datasheet between variants.
    """
    series = re.sub(r"[\s\-_/]*\d+([.,]\d+)?\s*[a-zA-Z]{0,3}$", "", model).strip() or model
    return f"{slug(manufacturer)}__{slug(series)}"


class CleaningAgent:
    name = "cleaning"

    def __init__(self, config: CleaningConfig | None = None) -> None:
        self.config = config or CleaningConfig()

    def run(self, records: list[ModelRecord]) -> CleaningOutput:
        models: list[CleanedModel] = []
        rejected: list[RejectedRow] = []
        warnings: list[str] = []
        seen: set[str] = set()

        for rec in records:
            manufacturer = normalize_name(rec.manufacturer)
            model = normalize_name(rec.model)

            def reject(reason: str, rec=rec, manufacturer=manufacturer, model=model) -> None:
                rejected.append(
                    RejectedRow(
                        row_number=rec.row_number,
                        manufacturer=manufacturer,
                        model=model,
                        reason=reason,
                    )
                )

            model_id = make_model_id(manufacturer, model)
            if model_id in seen:
                reject("duplicate model")
                continue

            power = parse_power_w(rec.ac_power_raw)
            if rec.ac_power_raw and power is None:
                warnings.append(f"row {rec.row_number}: unparsable AC power {rec.ac_power_raw!r}")
            valid_until = parse_date(rec.acceptance_valid_until_raw)
            if rec.acceptance_valid_until_raw and valid_until is None:
                warnings.append(
                    f"row {rec.row_number}: unparsable date {rec.acceptance_valid_until_raw!r}"
                )

            reason = self._date_filter(valid_until)
            if reason:
                reject(reason)
                continue

            seen.add(model_id)
            models.append(
                CleanedModel(
                    model_id=model_id,
                    manufacturer=manufacturer,
                    model=model,
                    ac_power_w=power,
                    acceptance_valid_until=valid_until,
                    family_key=family_key(manufacturer, model),
                    source_row=rec.row_number,
                )
            )
        return CleaningOutput(models=models, rejected=rejected, warnings=warnings)

    def _date_filter(self, valid_until: date | None) -> str | None:
        cfg = self.config
        if cfg.valid_until_min is None and cfg.valid_until_max is None:
            return None
        if valid_until is None:
            return None if cfg.keep_missing_date else "no acceptance date"
        if cfg.valid_until_min and valid_until < cfg.valid_until_min:
            return f"acceptance ends {valid_until} < {cfg.valid_until_min}"
        if cfg.valid_until_max and valid_until > cfg.valid_until_max:
            return f"acceptance ends {valid_until} > {cfg.valid_until_max}"
        return None
