"""ValidationAgent (Person B) — code-first verification and cross-checks on extracted values.

Reuses quote/value verification from ``agents.extraction`` without duplicating it,
and drives all field-specific checks (CSV cross-checks, plausible ranges, slash-pair
warnings, tilde tokens) from ``ValidationRules`` so no field names are hardcoded.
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
    allow_slash_values: bool = False
    flag_slash_values: bool = False
    allow_tilde_token: bool = False


class CSVCrosscheckRule(_Frozen):
    field: str = Field(min_length=1)
    model_attr: str = "ac_power_w"
    unit: str = "W"
    tolerance: float | None = Field(default=None, ge=0.0, le=1.0)
    suppress_multicolumn_on_match: bool = True


class ValidationRules(_Frozen):
    version: str = "1"
    power_tolerance: float = Field(default=0.05, ge=0.0, le=1.0)
    csv_crosschecks: tuple[CSVCrosscheckRule, ...] = ()
    family_qualifier_words: tuple[str, ...] = ()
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


def _wildcard_x_matches(pdf_tok: str, target_tok: str) -> bool:
    """Match lowercase 'x' in ``pdf_tok`` as a single-character wildcard [A-Za-z0-9]."""
    if "x" not in pdf_tok or len(pdf_tok) < 4:
        return False
    if sum(ch != "x" for ch in pdf_tok if ch.isalnum()) < 2:
        return False
    pattern = "".join(r"[A-Za-z0-9]" if ch == "x" else re.escape(ch) for ch in pdf_tok)
    return re.fullmatch(pattern, target_tok, re.IGNORECASE) is not None


def _token_present(token: str, full_text: str) -> bool:
    pattern = rf"(?<![A-Za-z0-9.]){re.escape(token)}(?![A-Za-z0-9.])"
    if re.search(pattern, full_text, re.IGNORECASE) is not None:
        return True
    for m in re.finditer(r"[A-Za-z0-9.-]+", full_text):
        if _wildcard_x_matches(m.group(0), token):
            return True
    return False


def _missing_model_tokens(model_name: str, pages: list[PageContent]) -> list[str]:
    """Check model tokens separately so multi-part model names needn't be contiguous."""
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
    r"(?<![A-Za-z0-9.])([+-]?\d+(?:[.,]\d+)*)"
    r"(?:\s*(?:%|°C|[kKmMgG]?(?:[WwVvAa]+|[Hh][Zz]|[Bb])|[mMuUµ]?[sS]))?"
    r"\s*(?:-|–|to)\s*"
    r"([+-]?\d+(?:[.,]\d+)*)"
)
_PAIR_RE = re.compile(r"(?<![A-Za-z0-9.])(\d+(?:[.,]\d+)*)\s*/\s*(\d+(?:[.,]\d+)*)")
_TILDE_NUM_RE = re.compile(r"(?<![A-Za-z0-9.])(\d+)\s*~")
_STANDALONE_NUM_RE = re.compile(r"(?<![A-Za-z0-9.])([+-]?\d+(?:[.,]\d+)*)")
_CODE_TOKEN_RE = re.compile(r"\b(?:(?i:IP)\s*\d{2}|[A-Z]{2,6}-?\d{2,4}[A-Z0-9]*)\b")
_SLASH_PAIR_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s*/\s*\d+(?:[.,]\d+)?\b")


def _extract_snippet_column_tokens(
    snippet: str, spec: FieldSpec, *, allow_tilde: bool = False
) -> list[str]:
    """Extract column-level value tokens without splitting ranges or slash pairs."""
    if spec.type is FieldType.STRING:
        return [compact(m.group(0)) for m in _CODE_TOKEN_RE.finditer(snippet)]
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

    for m in _TILDE_NUM_RE.finditer(snippet):
        if _overlaps(*m.span()):
            continue
        if allow_tilde:
            tokens.append(f"tilde:{int(m.group(1))}")
        covered.append(m.span())

    for m in _STANDALONE_NUM_RE.finditer(snippet):
        if _overlaps(*m.span()):
            continue
        val = parse_number_token(m.group(1))
        if val is not None:
            tokens.append(f"num:{val}")
            covered.append(m.span())

    return tokens


def _has_multiple_column_values(
    ev: ExtractedValue, spec: FieldSpec, page: PageContent, *, allow_tilde: bool = False
) -> bool:
    if not ev.snippet:
        return False
    matched = _find_matching_table_row(ev.snippet, page)
    if matched is not None:
        row, val_start = matched
        tail = [c for c in row[val_start:] if c is not None]
        if tail:
            return len(set(tail)) >= 2
    col_tokens = _extract_snippet_column_tokens(ev.snippet, spec, allow_tilde=allow_tilde)
    return len(set(col_tokens)) >= 2


# ----------------------------------------------------------------------- agent


class ValidationAgent:
    """Validates extracted values using quote verification, configured crosschecks, and ranges."""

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

        # 2. Rule-driven CSV cross-checks (e.g. rated_ac_power vs CleanedModel.ac_power_w).
        suppressed_multicolumn: set[str] = set()
        for cc in self.rules.csv_crosschecks:
            ev = checked.get(cc.field)
            csv_val = getattr(model, cc.model_attr, None)
            if ev is None or ev.is_na or csv_val is None:
                continue
            if isinstance(ev.value, bool) or not isinstance(ev.value, (int, float)):
                continue
            spec = self.schema.get(cc.field)
            extracted_val = _convert_unit(float(ev.value), ev.unit or spec.unit or cc.unit, cc.unit)
            if extracted_val is None:
                issues.append(
                    ValidationIssue(
                        model_id=result.model_id,
                        field=cc.field,
                        severity=Severity.WARNING,
                        reason=(f"cannot convert unit {ev.unit!r} to {cc.unit} for CSV crosscheck"),
                        value=ev.value,
                    )
                )
                continue
            tol = cc.tolerance if cc.tolerance is not None else self.rules.power_tolerance
            allowed = tol * max(float(csv_val), 1.0)
            if abs(extracted_val - float(csv_val)) <= allowed:
                if cc.suppress_multicolumn_on_match:
                    suppressed_multicolumn.add(cc.field)
            else:
                issues.append(
                    ValidationIssue(
                        model_id=result.model_id,
                        field=cc.field,
                        severity=Severity.WARNING,
                        reason=(
                            f"extracted {cc.field} {extracted_val:g} {cc.unit} differs from "
                            f"CSV {float(csv_val):g} {cc.unit} beyond {tol:.0%} tolerance"
                        ),
                        value=ev.value,
                    )
                )

        # 3. Plausible ranges, multi-column ambiguity, and rule-driven slash-pair warnings.
        for field_name, ev in checked.items():
            if ev.is_na:
                continue
            spec = self.schema.get(field_name)
            rule = self.rules.ranges.get(field_name)

            if ev.page in page_by_num and page_by_num[ev.page].is_ocr:
                issues.append(
                    ValidationIssue(
                        model_id=result.model_id,
                        field=field_name,
                        severity=Severity.WARNING,
                        reason=f"extracted from OCR page {ev.page}; manual review needed",
                        value=ev.value,
                    )
                )

            if rule is not None and not isinstance(ev.value, bool):
                numeric_candidates: list[float] = []
                if isinstance(ev.value, (int, float)):
                    numeric_candidates = [float(ev.value)]
                elif rule.allow_slash_values and isinstance(ev.value, str) and "/" in ev.value:
                    parsed = [parse_number_token(part.strip()) for part in ev.value.split("/")]
                    if all(p is not None for p in parsed):
                        numeric_candidates = [float(p) for p in parsed if p is not None]

                for raw_num in numeric_candidates:
                    scaled = _convert_unit(raw_num, ev.unit or spec.unit, rule.unit or spec.unit)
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
                                    f"value {scaled:g} {rule.unit or ''} is outside "
                                    f"plausible range [{rule.min}, {rule.max}]"
                                ).strip(),
                                value=ev.value,
                            )
                        )

            allow_tilde = rule.allow_tilde_token if rule is not None else False
            if (
                ev.page in page_by_num
                and field_name not in suppressed_multicolumn
                and _has_multiple_column_values(
                    ev, spec, page_by_num[ev.page], allow_tilde=allow_tilde
                )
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
                rule is not None
                and rule.flag_slash_values
                and ev.snippet
                and _SLASH_PAIR_RE.search(ev.snippet)
            ):
                issues.append(
                    ValidationIssue(
                        model_id=result.model_id,
                        field=field_name,
                        severity=Severity.WARNING,
                        reason=(
                            "source lists multiple slash-separated values (e.g. 220/230); "
                            "manual review needed"
                        ),
                        value=ev.value,
                    )
                )

            if self.rules.family_qualifier_words and ev.snippet:
                matched_phrases = [
                    phrase
                    for phrase in self.rules.family_qualifier_words
                    if re.search(
                        rf"(?<![A-Za-z0-9]){re.escape(phrase)}(?![A-Za-z0-9])",
                        ev.snippet,
                        re.IGNORECASE,
                    )
                ]
                if matched_phrases:
                    issues.append(
                        ValidationIssue(
                            model_id=result.model_id,
                            field=field_name,
                            severity=Severity.WARNING,
                            reason=(
                                f"quote contains family/ceiling phrasing ({matched_phrases[0]!r}); "
                                "verify value applies to target model"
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
