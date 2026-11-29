"""ValidationAgent (Person B) — code-first verification and cross-checks on extracted values.

Reuses quote/value verification from ``agents.extraction`` without duplicating it,
cross-checks rated AC power against CSV power, checks plausible ranges from
``config/validation_rules.yaml``, checks target model presence across the PDF,
flags multi-column rows whose columns differ, and flags dual-voltage nominal AC
sources (e.g. ``220/230``).
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field

from agents.extraction import (
    UNIT_MULTIPLIERS,
    clean_table,
    guess_value_start,
    norm_ws,
    parse_number_token,
    snippet_on_page,
    snippet_supports_value,
)
from domain.models import (
    CleanedModel,
    ExtractedValue,
    ExtractionResult,
    PageContent,
    Severity,
    ValidationIssue,
)
from domain.naming import compact
from domain.schema import ExtractionSchema, FieldSpec, FieldType


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RangeRule(_Frozen):
    unit: str | None = None
    min: float | None = None
    max: float | None = None


class ValidationRules(_Frozen):
    version: str = "1"
    power_tolerance: float = Field(default=0.05, ge=0.0, le=1.0)
    ranges: dict[str, RangeRule] = Field(default_factory=dict)


class ValidationOutput(_Frozen):
    result: ExtractionResult
    issues: list[ValidationIssue] = Field(default_factory=list)


# --------------------------------------------------------------------- helpers


def _convert_unit(value: float, from_unit: str | None, to_unit: str | None) -> float | None:
    if not to_unit or not from_unit:
        return value
    src = from_unit.strip().lower()
    dst = to_unit.strip().lower()
    if src == dst:
        return value
    mult = UNIT_MULTIPLIERS.get((src, dst))
    return value * mult if mult is not None else None


def _token_present(token: str, full_text: str) -> bool:
    pattern = rf"(?<![A-Za-z0-9.]){re.escape(token)}(?![A-Za-z0-9.])"
    return re.search(pattern, full_text, re.IGNORECASE) is not None


def _missing_model_tokens(model_name: str, pages: list[PageContent]) -> list[str]:
    """Check model tokens separately so 'Primo GEN24' + '5.0' needn't be contiguous."""
    parts: list[str] = []
    for p in pages:
        if p.text:
            parts.append(p.text)
        for table in p.tables:
            for row in table:
                cells = [norm_ws(c) for c in row if c is not None and norm_ws(c)]
                if cells:
                    parts.append(" ".join(cells))
    full_text = norm_ws(" ".join(parts))

    raw_tokens = [t for t in re.split(r"[\s/]+", model_name.strip()) if t]
    missing: list[str] = []
    for tok in raw_tokens:
        if _token_present(tok, full_text):
            continue
        if "-" in tok:
            subtokens = [s for s in tok.split("-") if s]
            if subtokens and all(_token_present(s, full_text) for s in subtokens):
                continue
        missing.append(tok)
    return missing


def _find_matching_table_row(
    snippet: str, page: PageContent
) -> tuple[list[str | None], int] | None:
    norm_snip = norm_ws(snippet)
    best: tuple[int, list[str | None], int] | None = None
    for raw_table in page.tables:
        rows = clean_table(raw_table)
        if not rows:
            continue
        val_start = guess_value_start(rows)
        for row in rows:
            row_str = " ".join(c for c in row if c is not None)
            if norm_snip in row_str:
                return row, val_start
            labels = [c for c in row[:val_start] if c is not None and len(c) >= 4]
            vals = [c for c in row[val_start:] if c is not None]
            if (
                labels
                and vals
                and any(lbl in norm_snip for lbl in labels)
                and any(v in norm_snip for v in vals)
            ):
                score = max(len(lbl) for lbl in labels if lbl in norm_snip)
                if best is None or score > best[0]:
                    best = (score, row, val_start)
    return (best[1], best[2]) if best is not None else None


_RANGE_RE = re.compile(
    r"(?<![A-Za-z0-9.])([+-]?\d+(?:[.,]\d+)*)\s*(?:-|–|to)\s*([+-]?\d+(?:[.,]\d+)*)"
)
_PAIR_RE = re.compile(r"(?<![A-Za-z0-9.])(\d+(?:[.,]\d+)*)\s*/\s*(\d+(?:[.,]\d+)*)")
_PHASE_RE = re.compile(r"(?<![A-Za-z0-9.])(\d+)\s*~")
_STANDALONE_NUM_RE = re.compile(r"(?<![A-Za-z0-9.])([+-]?\d+(?:[.,]\d+)*)")
_IP_CODE_RE = re.compile(r"\bIP\s*\d{2}\b", re.IGNORECASE)
_DUAL_VOLTAGE_RE = re.compile(r"\b\d{2,3}\s*/\s*\d{2,3}\b")


def _extract_snippet_column_tokens(snippet: str, spec: FieldSpec) -> list[str]:
    """Extract column-level value tokens without splitting ranges or slash pairs."""
    if spec.type is FieldType.STRING:
        return [compact(m.group(0)) for m in _IP_CODE_RE.finditer(snippet)]
    if spec.type not in (FieldType.NUMBER, FieldType.INTEGER):
        return []

    tokens: list[str] = []
    covered: list[tuple[int, int]] = []

    def _overlaps(start: int, end: int) -> bool:
        return any(s < end and start < e for s, e in covered)

    for m in _RANGE_RE.finditer(snippet):
        a = parse_number_token(m.group(1))
        b = parse_number_token(m.group(2))
        if a is not None and b is not None:
            tokens.append(f"range:{a}-{b}")
            covered.append(m.span())

    for m in _PAIR_RE.finditer(snippet):
        if _overlaps(*m.span()):
            continue
        a = parse_number_token(m.group(1))
        b = parse_number_token(m.group(2))
        if a is not None and b is not None:
            tokens.append(f"pair:{a}/{b}")
            covered.append(m.span())

    for m in _PHASE_RE.finditer(snippet):
        if _overlaps(*m.span()):
            continue
        if spec.name == "phases":
            tokens.append(f"phase:{int(m.group(1))}")
        covered.append(m.span())

    for m in _STANDALONE_NUM_RE.finditer(snippet):
        if _overlaps(*m.span()):
            continue
        val = parse_number_token(m.group(1))
        if val is not None:
            tokens.append(f"num:{val}")
            covered.append(m.span())

    return tokens


def _has_multiple_column_values(ev: ExtractedValue, spec: FieldSpec, page: PageContent) -> bool:
    if not ev.snippet:
        return False
    matched = _find_matching_table_row(ev.snippet, page)
    if matched is not None:
        row, val_start = matched
        tail = [c for c in row[val_start:] if c is not None]
        if tail:
            return len(set(tail)) >= 2
    col_tokens = _extract_snippet_column_tokens(ev.snippet, spec)
    return len(set(col_tokens)) >= 2


# ----------------------------------------------------------------------- agent


class ValidationAgent:
    """Validates extracted values using quote verification, CSV power, ranges, and ambiguity."""

    name = "validation"

    def __init__(
        self,
        schema: ExtractionSchema,
        rules: ValidationRules | None = None,
    ) -> None:
        self.schema = schema
        self.rules = rules or ValidationRules()

    def run(
        self,
        result: ExtractionResult,
        model: CleanedModel,
        pages: list[PageContent],
    ) -> ValidationOutput:
        page_by_num = {p.page: p for p in pages}
        issues: list[ValidationIssue] = []
        checked: dict[str, ExtractedValue] = {}

        missing = _missing_model_tokens(model.model, pages)
        if missing:
            issues.append(
                ValidationIssue(
                    model_id=result.model_id,
                    field=None,
                    severity=Severity.WARNING,
                    reason=f"target model tokens not found in PDF: {missing}",
                )
            )

        # 1. Re-verify quote existence + snippet-value support for every non-NA value.
        for field_name, ev in result.values.items():
            if ev.is_na:
                checked[field_name] = (
                    ev.model_copy(update={"verified": False}) if ev.verified else ev
                )
                continue
            try:
                spec = self.schema.get(field_name)
            except KeyError:
                issues.append(
                    ValidationIssue(
                        model_id=result.model_id,
                        field=field_name,
                        severity=Severity.ERROR,
                        reason=f"field '{field_name}' is not in the extraction schema",
                        value=ev.value,
                    )
                )
                checked[field_name] = ExtractedValue.na(field_name, source_file=ev.source_file)
                continue

            reason = self._evidence_failure_reason(ev, spec, page_by_num)
            if reason is not None:
                issues.append(
                    ValidationIssue(
                        model_id=result.model_id,
                        field=field_name,
                        severity=Severity.ERROR,
                        reason=reason,
                        value=ev.value,
                    )
                )
                checked[field_name] = ExtractedValue.na(field_name, source_file=ev.source_file)
            else:
                checked[field_name] = ev.model_copy(update={"verified": True})

        # 2. Cross-check rated_ac_power against CSV ac_power_w (skip if ac_power_w is None).
        power_matches_csv = False
        ac_ev = checked.get("rated_ac_power")
        if ac_ev is not None and not ac_ev.is_na and model.ac_power_w is not None:
            power_spec = self.schema.get("rated_ac_power")
            extracted_w = (
                _convert_unit(float(ac_ev.value), ac_ev.unit or power_spec.unit or "W", "W")
                if not isinstance(ac_ev.value, bool) and isinstance(ac_ev.value, (int, float))
                else None
            )
            if extracted_w is None:
                issues.append(
                    ValidationIssue(
                        model_id=result.model_id,
                        field="rated_ac_power",
                        severity=Severity.WARNING,
                        reason=f"cannot convert unit {ac_ev.unit!r} to W for CSV power check",
                        value=ac_ev.value,
                    )
                )
            else:
                allowed = self.rules.power_tolerance * max(model.ac_power_w, 1.0)
                if abs(extracted_w - model.ac_power_w) <= allowed:
                    power_matches_csv = True
                else:
                    issues.append(
                        ValidationIssue(
                            model_id=result.model_id,
                            field="rated_ac_power",
                            severity=Severity.WARNING,
                            reason=(
                                f"extracted power {extracted_w:g} W differs from CSV "
                                f"{model.ac_power_w:g} W beyond "
                                f"{self.rules.power_tolerance:.0%} tolerance"
                            ),
                            value=ac_ev.value,
                        )
                    )

        # 3. Plausible ranges, multi-column ambiguity, and nominal_ac_voltage dual values.
        for field_name, ev in checked.items():
            if ev.is_na:
                continue
            spec = self.schema.get(field_name)

            rule = self.rules.ranges.get(field_name)
            if (
                rule is not None
                and not isinstance(ev.value, bool)
                and isinstance(ev.value, (int, float))
            ):
                scaled = _convert_unit(
                    float(ev.value), ev.unit or spec.unit, rule.unit or spec.unit
                )
                if scaled is not None and (
                    (rule.min is not None and scaled < rule.min)
                    or (rule.max is not None and scaled > rule.max)
                ):
                    issues.append(
                        ValidationIssue(
                            model_id=result.model_id,
                            field=field_name,
                            severity=Severity.WARNING,
                            reason=(
                                f"value {scaled:g} {rule.unit or ''} is outside plausible range "
                                f"[{rule.min}, {rule.max}]"
                            ).strip(),
                            value=ev.value,
                        )
                    )

            if (
                ev.page in page_by_num
                and not (field_name == "rated_ac_power" and power_matches_csv)
                and _has_multiple_column_values(ev, spec, page_by_num[ev.page])
            ):
                issues.append(
                    ValidationIssue(
                        model_id=result.model_id,
                        field=field_name,
                        severity=Severity.WARNING,
                        reason=(
                            "quoted row has different values across columns; "
                            "manual review needed to confirm model column"
                        ),
                        value=ev.value,
                    )
                )

            if (
                field_name == "nominal_ac_voltage"
                and ev.snippet
                and _DUAL_VOLTAGE_RE.search(ev.snippet)
            ):
                issues.append(
                    ValidationIssue(
                        model_id=result.model_id,
                        field="nominal_ac_voltage",
                        severity=Severity.WARNING,
                        reason=(
                            "source lists multiple nominal AC voltages (e.g. 220/230); "
                            "manual review needed"
                        ),
                        value=ev.value,
                    )
                )

        checked_result = result.model_copy(update={"values": checked})
        return ValidationOutput(result=checked_result, issues=issues)

    @staticmethod
    def _evidence_failure_reason(
        ev: ExtractedValue, spec: FieldSpec, page_by_num: dict[int, PageContent]
    ) -> str | None:
        if ev.page is None or ev.page not in page_by_num:
            return f"cited page {ev.page!r} does not exist in PDF"
        if not ev.snippet or not ev.snippet.strip():
            return "missing verbatim snippet"
        page = page_by_num[ev.page]
        if not snippet_on_page(ev.snippet, page):
            return f"snippet not found on page {ev.page}"
        if not snippet_supports_value(ev.value, spec, ev.snippet):
            return f"snippet does not support value {ev.value!r}"
        return None
