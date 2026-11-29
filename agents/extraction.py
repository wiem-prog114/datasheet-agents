"""ExtractionAgent (Person B) — extracts schema fields from a datasheet PDF for one model.

Reads PDF pages through the ``PDFReader`` port, formats tables (propagating
unambiguous model headers and annotating merged cells), asks ``LLMProvider`` to
fill the YAML ``ExtractionSchema`` for a single target model, and verifies in
code that every non-``NA`` value is backed by a verbatim snippet on the cited
page that actually supports that value.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from domain.models import (
    NA,
    CleanedModel,
    ExtractedValue,
    ExtractionResult,
    PageContent,
    Scalar,
)
from domain.naming import compact
from domain.schema import ExtractionSchema, FieldSpec, FieldType
from ports.llm import LLMProvider
from ports.ocr import OCRProvider
from ports.pdf_reader import PDFReader

_MODEL_HEADER_PREFIX_WORDS = frozenset(
    {
        "",
        "model",
        "models",
        "type",
        "variant",
        "modell",
        "modèle",
        "peripherals",
        "peripheral",
        "features",
        "parameter",
        "device",
        "part",
    }
)
_TRUE_TOKENS = frozenset({"true", "yes", "integrated", "included", "available", "ja", "oui", "1"})
_FALSE_TOKENS = frozenset({"false", "no", "none", "not", "nein", "non", "0"})
_UNIT_MULTIPLIERS: dict[tuple[str, str], float] = {
    ("kw", "w"): 1000.0,
    ("mw", "w"): 1_000_000.0,
    ("kva", "va"): 1000.0,
    ("mva", "va"): 1_000_000.0,
    ("kv", "v"): 1000.0,
    ("mv", "v"): 0.001,
    ("v", "mv"): 1000.0,
    ("ma", "a"): 0.001,
    ("a", "ma"): 1000.0,
    ("w", "kw"): 0.001,
    ("va", "kva"): 0.001,
    ("v", "kv"): 0.001,
    ("g", "kg"): 0.001,
    ("kg", "g"): 1000.0,
    # Frequency
    ("hz", "khz"): 0.001,
    ("khz", "hz"): 1000.0,
    ("khz", "mhz"): 0.001,
    ("mhz", "khz"): 1000.0,
    ("hz", "mhz"): 1e-6,
    ("mhz", "hz"): 1_000_000.0,
    ("ghz", "mhz"): 1000.0,
    ("mhz", "ghz"): 0.001,
    # Binary memory (IEC/JEDEC convention: 1 MB = 1024 KB, 1 GB = 1024 MB)
    ("mb", "kb"): 1024.0,
    ("kb", "mb"): 1.0 / 1024.0,
    ("gb", "mb"): 1024.0,
    ("mb", "gb"): 1.0 / 1024.0,
    ("gb", "kb"): 1024.0 * 1024.0,
    ("kb", "gb"): 1.0 / (1024.0 * 1024.0),
}


class _LLMFieldEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str = Field(min_length=1)
    value: Scalar | None = NA
    unit: str | None = None
    page: int | None = Field(default=None, ge=1)
    snippet: str | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class _LLMExtractionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    values: list[_LLMFieldEntry]


# ----------------------------------------------------------------- text & tables


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _clean_cell(cell: str | None) -> str | None:
    if cell is None:
        return None
    cleaned = _norm_ws(cell)
    return cleaned if cleaned else None


def _clean_table(table: list[list[str | None]]) -> list[list[str | None]]:
    rows = [[_clean_cell(c) for c in row] for row in table]
    non_blank = [row for row in rows if any(c is not None for c in row)]
    if not non_blank:
        return []
    # Require at least one row with >= 2 non-empty cells to skip chart-axis noise.
    if not any(sum(c is not None for c in row) >= 2 for row in non_blank):
        return []
    width = max(len(r) for r in non_blank)
    return [r + [None] * (width - len(r)) for r in non_blank]


def _guess_value_start(rows: list[list[str | None]]) -> int:
    """Find the column index where model value columns begin (after label/unit cols)."""
    width = len(rows[0])
    if width <= 2:
        return 1 if width == 2 else 0

    # Check if col 0 is mostly empty (rotated section sidebar) while col 1 holds labels.
    col0_filled = sum(r[0] is not None for r in rows)
    col1_filled = sum(r[1] is not None for r in rows)
    if col0_filled <= max(1, len(rows) // 3) and (
        col1_filled > col0_filled
        or (col1_filled == col0_filled and width >= 4 and rows[0][1] is None and rows[0][2] is None)
    ):
        label_col = 1
    else:
        label_col = 0
    cand = label_col + 1
    if cand + 1 < width:
        # Sub-label column (row 0 empty in col 1 while data rows indent sub-labels under col 0).
        if (
            label_col == 0
            and rows[0][cand] is None
            and any(r[0] is None and r[cand] is not None for r in rows[1:])
        ):
            return cand + 1
        # Short tokens (<= 8 chars, e.g. 'W', 'V', '%') in cand indicate a unit column.
        col_vals = [r[cand] for r in rows if r[cand] is not None]
        if (
            col_vals
            and all(len(v) <= 8 for v in col_vals)
            and sum(not any(ch.isdigit() for ch in v) for v in col_vals) >= len(col_vals) * 0.7
        ):
            return cand + 1
    return cand


def _looks_like_repeating_subheader(values: list[str | None]) -> bool:
    non_empty = [v for v in values if v is not None]
    if len(non_empty) < 2:
        return False
    for period in range(1, len(values) // 2 + 1):
        if len(values) % period != 0:
            continue
        chunk = values[:period]
        if any(c is not None for c in chunk) and chunk * (len(values) // period) == values:
            return True
    return False


def _detect_model_header(
    rows: list[list[str | None]], val_start: int
) -> tuple[int, list[str], list[str]] | None:
    """Detect an explicit model-header row in the first two rows.

    Returns ``(header_row_idx, distinct_model_names, expanded_col_headers)`` or ``None``.
    """
    if len(rows) < 2:
        return None
    for idx in range(2):
        row = rows[idx]
        prefix = [c or "" for c in row[:val_start]]
        tail = row[val_start:]
        non_empty = [c for c in tail if c is not None]
        if len(non_empty) < 2 or len(set(non_empty)) != len(non_empty):
            continue
        if _looks_like_repeating_subheader(tail):
            continue
        prefix_ok = all(p.lower() in _MODEL_HEADER_PREFIX_WORDS for p in prefix)
        top_alpha_header = (
            idx == 0
            and sum(bool(p) for p in prefix) <= 1
            and len(non_empty) >= 3
            and all(any(ch.isalpha() for ch in c) for c in non_empty)
        )
        if not (prefix_ok or top_alpha_header):
            continue
        expanded: list[str] = []
        current = ""
        for cell in tail:
            if cell is not None:
                current = cell
            expanded.append(current)
        return idx, non_empty, expanded
    return None


def _can_inherit_headers(
    rows: list[list[str | None]], val_start: int, active_models: list[str]
) -> list[str] | None:
    """Return expanded column headers if ``active_models`` maps unambiguously onto the table."""
    if not active_models:
        return None
    width = len(rows[0])
    num_val_cols = width - val_start
    n_models = len(active_models)
    if num_val_cols < n_models or num_val_cols % n_models != 0:
        return None
    block = num_val_cols // n_models
    if block > 1:
        for row in rows:
            tail = row[val_start:]
            non_empty_indices = [i for i, c in enumerate(tail) if c is not None]
            if len(non_empty_indices) <= 1:
                continue  # single shared value or empty row
            if len(non_empty_indices) == num_val_cols:
                continue  # every sub-column filled
            if not all(i % block == 0 for i in non_empty_indices):
                return None
    expanded: list[str] = []
    for name in active_models:
        expanded.extend([name] * block)
    return expanded


def _format_table(
    table_idx: int,
    rows: list[list[str | None]],
    val_start: int,
    col_headers: list[str] | None,
    header_source: str,
    header_row_idx: int | None,
) -> str:
    lines: list[str] = []
    if col_headers:
        unique_models = list(dict.fromkeys(col_headers))
        lines.append(f"Table {table_idx} ({header_source}: {' | '.join(unique_models)}):")
        prefix_labels = [f"Col{i}" for i in range(val_start)]
        if val_start >= 1:
            prefix_labels[-1] = "Unit" if val_start >= 2 else "Parameter"
        if val_start >= 2:
            prefix_labels[-2] = "Parameter"
        lines.append(" | ".join([*prefix_labels, *col_headers]))
    else:
        lines.append(f"Table {table_idx} (unlabelled columns):")

    for r_idx, row in enumerate(rows):
        if r_idx == header_row_idx:
            continue
        prefix = [c or "" for c in row[:val_start]]
        tail = row[val_start:]
        non_empty_tail = [c for c in tail if c is not None]
        if tail and tail[0] is not None and len(non_empty_tail) == 1 and len(tail) > 1:
            rendered_tail = [f"[shared across columns: {tail[0]}]"]
        else:
            rendered_tail = [c if c is not None else "←" for c in tail]
        lines.append(" | ".join([*prefix, *rendered_tail]))
    return "\n".join(lines)


def _format_page_tables_text(page: PageContent) -> str:
    """Return the formatted table text for one page (the same text sent in the LLM prompt).

    Used both by :func:`format_pages_for_prompt` and by :func:`_snippet_on_page` so that
    snippets quoted from the formatted representation (with ``|`` and ``←`` markers) can be
    verified in code — without calling the LLM again.
    """
    parts: list[str] = []
    active_models: list[str] = []
    table_num = 0
    for raw_table in page.tables:
        rows = _clean_table(raw_table)
        if not rows:
            continue
        table_num += 1
        val_start = _guess_value_start(rows)
        detected = _detect_model_header(rows, val_start)
        if detected is not None:
            header_row_idx, active_models, expanded = detected
            parts.append(
                _format_table(table_num, rows, val_start, expanded, "model headers", header_row_idx)
            )
        else:
            inherited = _can_inherit_headers(rows, val_start, active_models)
            parts.append(
                _format_table(
                    table_num, rows, val_start, inherited, "inherited model headers", None
                )
            )
    return "\n".join(parts)


def format_pages_for_prompt(pages: list[PageContent]) -> str:
    """Format all pages (unambiguous table headers + raw page text) for the LLM prompt."""
    sections: list[str] = []
    for page in pages:
        parts = [
            f"=== PAGE {page.page} ===",
            _format_page_tables_text(page),
            "RAW PAGE TEXT:",
            page.text if page.text else "(empty text layer)",
        ]
        sections.append("\n".join(parts))
    return "\n\n".join(sections)


# ----------------------------------------------------------- value verification


def _page_searchable_blobs(page: PageContent) -> tuple[str, str, str]:
    """Return (page_text, raw_table_blob, formatted_table_blob) for snippet matching.

    Three blobs are searched so that snippets quoted from either the raw page text,
    the space-joined cell representation, or the formatted ``|``/``←`` representation
    that the LLM receives in the prompt are all accepted.
    """
    text_blob = _norm_ws(page.text)
    row_strings: list[str] = []
    for table in page.tables:
        for row in table:
            cells = [_norm_ws(c) for c in row if c is not None and _norm_ws(c)]
            if cells:
                row_strings.append(" ".join(cells))
    raw_table_blob = _norm_ws(" ".join(row_strings))
    # Formatted blob: same representation we send to the LLM (includes | and ← markers,
    # and [shared across columns: ...] annotations).  Calling _format_page_tables_text
    # here is correct because the function is deterministic and cheap for a single page.
    formatted_table_blob = _norm_ws(_format_page_tables_text(page))
    return text_blob, raw_table_blob, formatted_table_blob


def _snippet_on_page(snippet: str, page: PageContent) -> bool:
    norm = _norm_ws(snippet)
    if not norm or not re.search(r"[A-Za-z0-9]", norm):
        return False
    text_blob, raw_table_blob, formatted_table_blob = _page_searchable_blobs(page)
    return norm in text_blob or norm in raw_table_blob or norm in formatted_table_blob


def _parse_number_token(token: str) -> float | None:
    # Thousands-separated integer/decimal, e.g. '5,000' or '12,500.5'
    if re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?", token):
        return float(token.replace(",", ""))
    # Dot thousands-separated with comma decimal, e.g. '5.000' or '5.000,5'
    if re.fullmatch(r"[+-]?\d{1,3}(?:\.\d{3})+(?:,\d+)?", token):
        return float(token.replace(".", "").replace(",", "."))
    # European decimal comma (1-2 decimal places), e.g. '97,6' or '1,5'
    if re.fullmatch(r"[+-]?\d+,\d{1,2}", token):
        return float(token.replace(",", "."))
    # Plain integer/decimal
    try:
        return float(token.replace(",", ""))
    except ValueError:
        return None


_NUM_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9.])"
    r"([+-]?\d+(?:[.,]\d+)*)"
    r"(?:\s*(%|°C|[kKmMgG]?(?:[WwVvAa]+|[Hh][Zz]|[Bb])|[mMuUµ]?[sS]|~))?"
)


def _extract_numbers_with_units(snippet: str) -> list[tuple[float, str]]:
    results: list[tuple[float, str]] = []
    for match in _NUM_UNIT_RE.finditer(snippet):
        raw_num, unit = match.group(1), (match.group(2) or "").strip()
        # Treat '65 - 600' or '65-600' as positive upper bound, not negative '-600'.
        if raw_num.startswith("-"):
            before = snippet[: match.start()].rstrip()
            if before and (before[-1].isdigit() or before[-1] in "~%"):
                raw_num = raw_num[1:]
        val = _parse_number_token(raw_num)
        if val is not None:
            results.append((val, unit))
    return results


def _numbers_match(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-6 * max(1.0, abs(b))


def _snippet_supports_number(target: float, spec: FieldSpec, snippet: str) -> bool:
    target_unit = (spec.unit or "").lower()
    for num, raw_unit in _extract_numbers_with_units(snippet):
        if _numbers_match(num, target):
            return True
        if target_unit and raw_unit:
            mult = _UNIT_MULTIPLIERS.get((raw_unit.lower(), target_unit))
            if mult is not None and _numbers_match(num * mult, target):
                return True
    return False


def _snippet_supports_value(value: Scalar, spec: FieldSpec, snippet: str) -> bool:
    if spec.type in (FieldType.NUMBER, FieldType.INTEGER):
        if isinstance(value, str) and "/" in value:
            if "/" not in snippet:
                return False
            parts = [p.strip() for p in value.split("/")]
            if len(parts) < 2 or any(not p for p in parts):
                return False
            nums = [_parse_number_token(p) for p in parts]
            return all(n is not None and _snippet_supports_number(n, spec, snippet) for n in nums)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        return _snippet_supports_number(float(value), spec, snippet)
    if spec.type is FieldType.STRING:
        c_val = compact(str(value))
        return bool(c_val) and c_val in compact(snippet)
    if spec.type is FieldType.BOOLEAN:
        if not isinstance(value, bool):
            return False
        words = set(re.findall(r"[a-z0-9]+", snippet.lower()))
        return bool(words & (_TRUE_TOKENS if value else _FALSE_TOKENS))
    if spec.type is FieldType.DATE:
        c_val = compact(str(value))
        if c_val and c_val in compact(snippet):
            return True
        parts = re.findall(r"\d+", str(value))
        snippet_nums = re.findall(r"\d+", snippet)
        return len(parts) == 3 and all(
            p.lstrip("0") in [s.lstrip("0") for s in snippet_nums] for p in parts
        )
    return False


# Public aliases reused by ValidationAgent (no behavioral change).
UNIT_MULTIPLIERS = _UNIT_MULTIPLIERS
norm_ws = _norm_ws
clean_table = _clean_table
guess_value_start = _guess_value_start
snippet_on_page = _snippet_on_page
parse_number_token = _parse_number_token
snippet_supports_value = _snippet_supports_value


def _coerce_slash_numbers(raw: str, spec: FieldSpec) -> str | None:
    """Normalize slash-separated numeric values (e.g. '220 / 230 / 240' -> '220/230/240')."""
    if "/" not in raw:
        return None
    parts = [p.strip() for p in raw.split("/")]
    if len(parts) < 2 or any(not p for p in parts):
        return None
    normalized: list[str] = []
    for part in parts:
        num = _parse_number_token(part)
        if num is None:
            return None
        if spec.type is FieldType.INTEGER and not num.is_integer():
            return None
        normalized.append(str(int(num)) if num.is_integer() else part)
    return "/".join(normalized)


def _coerce_value(raw: Scalar | None, spec: FieldSpec, *, allow_slash: bool = False) -> Scalar:
    if raw is None or raw == NA:
        return NA
    if allow_slash and spec.type in (FieldType.NUMBER, FieldType.INTEGER) and isinstance(raw, str):
        multi = _coerce_slash_numbers(raw, spec)
        if multi is not None:
            return multi
    if spec.type is FieldType.INTEGER:
        if isinstance(raw, bool):
            raise ValueError(f"field '{spec.name}' expects integer, got bool")
        if isinstance(raw, int):
            return raw
        if isinstance(raw, float) and raw.is_integer():
            return int(raw)
        raise ValueError(f"field '{spec.name}' expects integer, got {raw!r}")
    if spec.type is FieldType.NUMBER:
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ValueError(f"field '{spec.name}' expects number, got {raw!r}")
        return float(raw) if isinstance(raw, float) else raw
    if spec.type is FieldType.BOOLEAN:
        if not isinstance(raw, bool):
            raise ValueError(f"field '{spec.name}' expects boolean, got {raw!r}")
        return raw
    if spec.type is FieldType.DATE:
        if not isinstance(raw, str):
            raise ValueError(f"field '{spec.name}' expects ISO date string, got {raw!r}")
        date.fromisoformat(raw.strip())
        return raw.strip()
    if spec.type is FieldType.STRING:
        if not isinstance(raw, str):
            raise ValueError(f"field '{spec.name}' expects string, got {raw!r}")
        cleaned = raw.strip()
        return cleaned if cleaned else NA
    return raw


DEFAULT_MAX_PAGES = 15
DEFAULT_MAX_CHARS = 100_000
DEFAULT_KEEP_FIRST_PAGES = 2

_FIELD_STOPWORDS = frozenset(
    {
        "max",
        "min",
        "count",
        "rated",
        "nominal",
        "operating",
        "supply",
        "type",
        "value",
        "total",
        "per",
        "in",
        "of",
        "the",
        "and",
        "or",
        # Common units so unit-only tokens never inflate page scores
        "w",
        "kw",
        "mw",
        "va",
        "kva",
        "mva",
        "v",
        "kv",
        "mv",
        "a",
        "ma",
        "hz",
        "khz",
        "mhz",
        "ghz",
        "kb",
        "mb",
        "gb",
        "g",
        "kg",
        "c",
        "mm",
        "s",
        "ms",
        "us",
    }
)


def _wildcard_x_matches(pdf_tok: str, target_tok: str) -> bool:
    """Match lowercase 'x' in ``pdf_tok`` as a single-character wildcard [A-Za-z0-9]."""
    if "x" not in pdf_tok or len(pdf_tok) < 4:
        return False
    if sum(ch != "x" for ch in pdf_tok if ch.isalnum()) < 2:
        return False
    pattern = "".join(r"[A-Za-z0-9]" if ch == "x" else re.escape(ch) for ch in pdf_tok)
    return re.fullmatch(pattern, target_tok, re.IGNORECASE) is not None


def _extract_schema_keywords(schema: ExtractionSchema) -> list[str]:
    """Return distinctive lowercase keywords/synonyms from schema fields, dropping noise."""
    keywords: list[str] = []
    seen: set[str] = set()
    unit_tokens = {f.unit.strip().lower() for f in schema.fields if f.unit and f.unit.strip()}

    def _add(kw: str) -> None:
        cleaned = _norm_ws(kw).lower()
        if (
            len(cleaned) <= 1
            or cleaned in _FIELD_STOPWORDS
            or cleaned in unit_tokens
            or cleaned in seen
        ):
            return
        seen.add(cleaned)
        keywords.append(cleaned)

    for spec in schema.fields:
        for part in spec.name.split("_"):
            _add(part)
        for syn in spec.synonyms:
            _add(syn)
    return keywords


def _page_searchable_text(page: PageContent) -> str:
    parts = [page.text] if page.text else []
    for table in page.tables:
        for row in table:
            cells = [_norm_ws(c) for c in row if c is not None and _norm_ws(c)]
            if cells:
                parts.append(" ".join(cells))
    return _norm_ws(" ".join(parts))


def score_page(
    page: PageContent,
    model: CleanedModel,
    schema_keywords: list[str],
) -> float:
    """Score one page locally (no LLM) by schema keywords, model tokens, and tables."""
    blob = _page_searchable_text(page)
    if not blob:
        return 0.0
    blob_lower = blob.lower()
    score = 0.0

    # 1. Schema field fragments & synonyms (distinctive keywords only)
    for kw in schema_keywords:
        if kw in blob_lower:
            score += 2.0 if " " in kw else 1.5

    # 2. Target model tokens (exact or lowercase 'x' wildcard)
    model_tokens = [t for t in re.split(r"[\s/]+", model.model.strip()) if len(t) > 1]
    page_tokens = re.findall(r"[A-Za-z0-9.-]+", blob)
    for m_tok in model_tokens:
        exact_pat = rf"(?<![A-Za-z0-9.]){re.escape(m_tok)}(?![A-Za-z0-9.])"
        if re.search(exact_pat, blob, re.IGNORECASE) is not None or any(
            _wildcard_x_matches(p_tok, m_tok) for p_tok in page_tokens
        ):
            score += 4.0

    # 3. Non-empty specification tables
    non_empty_tables = sum(1 for t in page.tables if _clean_table(t))
    score += non_empty_tables * 3.0
    return score


def select_pages(
    pages: list[PageContent],
    model: CleanedModel,
    schema: ExtractionSchema,
    *,
    max_pages: int = DEFAULT_MAX_PAGES,
    max_chars: int = DEFAULT_MAX_CHARS,
    keep_first_pages: int = DEFAULT_KEEP_FIRST_PAGES,
) -> list[PageContent]:
    """Select high-signal pages when a PDF exceeds ``max_pages`` or ``max_chars``.

    Short datasheets within both limits are returned unchanged. Original 1-based page
    numbers are always preserved.
    """
    if not pages:
        return []
    per_page_chars = [len(format_pages_for_prompt([p])) for p in pages]
    if len(pages) <= max_pages and sum(per_page_chars) <= max_chars:
        return list(pages)

    keep_count = min(max(keep_first_pages, 0), max_pages, len(pages))
    selected_indices: list[int] = list(range(keep_count))
    used_chars = sum(per_page_chars[i] for i in selected_indices)

    schema_keywords = _extract_schema_keywords(schema)
    candidates: list[tuple[float, int]] = []
    for idx in range(keep_count, len(pages)):
        candidates.append((score_page(pages[idx], model, schema_keywords), idx))
    # Highest score first; tie-break by earlier page index.
    candidates.sort(key=lambda item: (-item[0], item[1]))

    for _score, idx in candidates:
        if len(selected_indices) >= max_pages:
            break
        cost = per_page_chars[idx]
        if used_chars + cost > max_chars and selected_indices:
            continue
        selected_indices.append(idx)
        used_chars += cost

    selected_indices.sort()
    return [pages[i] for i in selected_indices]


# ----------------------------------------------------------------------- agent

_logger = logging.getLogger(__name__)


class ExtractionAgent:
    """Extracts YAML schema fields from one datasheet PDF for one target model."""

    name = "extraction"

    def __init__(
        self,
        pdf_reader: PDFReader,
        llm: LLMProvider,
        schema: ExtractionSchema,
        *,
        ocr: OCRProvider | None = None,
        ocr_languages: tuple[str, ...] = ("eng",),
        max_pages: int = DEFAULT_MAX_PAGES,
        max_chars: int = DEFAULT_MAX_CHARS,
        keep_first_pages: int = DEFAULT_KEEP_FIRST_PAGES,
        multi_value_fields: set[str] | frozenset[str] = frozenset(),
        max_retries: int = 2,
        temperature: float = 0.0,
    ) -> None:
        self.pdf_reader = pdf_reader
        self.llm = llm
        self.schema = schema
        self.ocr = ocr
        self.ocr_languages = ocr_languages
        self.max_pages = max_pages
        self.max_chars = max_chars
        self.keep_first_pages = keep_first_pages
        self.multi_value_fields = frozenset(multi_value_fields)
        self.max_retries = max_retries
        self.temperature = temperature
        self.last_ocr_warnings: list[str] = []
        self.last_total_pages: int = 0
        self.last_selected_pages: list[int] = []
        self.last_page_selection_note: str | None = None

    def build_prompt(self, model: CleanedModel, pages: list[PageContent]) -> str:
        schema_lines = []
        for f in self.schema.fields:
            unit = f.unit or "none"
            syns = ", ".join(f.synonyms) if f.synonyms else "none"
            req = "required" if f.required else "optional"
            multi_hint = (
                ' [if slash-separated values are listed, keep all joined with "/" e.g. "220/230"]'
                if f.name in self.multi_value_fields
                else ""
            )
            schema_lines.append(
                f"- {f.name} ({f.type.value}, unit={unit}, {req}): {f.description} "
                f"[synonyms: {syns}]{multi_hint}"
            )
        doc_text = format_pages_for_prompt(pages)
        return (
            f"Target product:\n"
            f"- Manufacturer: {model.manufacturer}\n"
            f"- Model: {model.model}\n\n"
            "Task: Extract the technical datasheet fields below ONLY for the exact target model.\n"
            "Rules:\n"
            "1. Family datasheets contain multiple model columns and merged cells ('←'). "
            "Pick ONLY the target model's column, preferring an exact column name over a "
            "wildcard column. Lowercase 'x' in a column header acts as a single-character "
            "wildcard (matching one letter/digit of the target model). If a wildcard column "
            "splits into multiple sub-columns with different values, only pick one if the "
            "datasheet shows which sub-column belongs to the target model; otherwise return "
            '"NA". Some tables do not repeat the model header; use the table\'s inherited '
            "headers when shown, or skip if ambiguous.\n"
            "2. If the target model is not in the PDF, or a field is missing/ambiguous for that "
            'model, set value to "NA" (with page=null, snippet=null, confidence=0.0).\n'
            "3. Every non-NA value MUST match the schema field type and unit, and MUST include "
            "the 1-based page number and a verbatim snippet copied from that page's RAW PAGE TEXT "
            "or table text showing that value.\n"
            "4. Never guess or invent values.\n\n"
            "Schema fields:\n" + "\n".join(schema_lines) + "\n\n"
            'Answer ONLY JSON matching {"values": [{"field": str, "value": scalar|"NA", '
            '"unit": str|null, "page": int|null, "snippet": str|null, "confidence": float}]}.\n\n'
            f"Datasheet content:\n{doc_text}"
        )

    def prepare_pages(self, pdf_path: Path) -> list[PageContent]:
        """Read PDF pages and run OCR fallback on pages with no text layer."""
        pdf_path = Path(pdf_path)
        raw_pages = self.pdf_reader.read_pages(pdf_path)
        self.last_ocr_warnings = []
        prepared: list[PageContent] = []
        for page in raw_pages:
            if page.text.strip():
                prepared.append(page)
                continue
            if self.ocr is None:
                msg = (
                    f"page {page.page} has no text layer and OCR is unavailable; "
                    "NA values may reflect unreadable scanned content"
                )
                _logger.warning(msg)
                self.last_ocr_warnings.append(msg)
                prepared.append(page)
                continue
            try:
                ocr_text = self.ocr.ocr_page(pdf_path, page.page, languages=self.ocr_languages)
            except Exception as exc:
                msg = (
                    f"page {page.page} has no text layer and OCR failed ({exc}); "
                    "NA values may reflect unreadable scanned content"
                )
                _logger.warning(msg)
                self.last_ocr_warnings.append(msg)
                prepared.append(page)
                continue
            if ocr_text and ocr_text.strip():
                prepared.append(
                    PageContent(
                        page=page.page,
                        text=ocr_text,
                        tables=page.tables,
                        is_ocr=True,
                    )
                )
            else:
                msg = (
                    f"page {page.page} has no text layer and OCR returned no text; "
                    "NA values may reflect unreadable scanned content"
                )
                _logger.warning(msg)
                self.last_ocr_warnings.append(msg)
                prepared.append(page)
        return prepared

    def run(
        self,
        model: CleanedModel,
        pdf_path: Path,
        *,
        pages: list[PageContent] | None = None,
    ) -> ExtractionResult:
        start = time.perf_counter()
        pdf_path = Path(pdf_path)
        if pages is None:
            pages = self.prepare_pages(pdf_path)
        source_file = str(pdf_path)
        page_by_num = {p.page: p for p in pages}

        selected_pages = select_pages(
            pages,
            model,
            self.schema,
            max_pages=self.max_pages,
            max_chars=self.max_chars,
            keep_first_pages=self.keep_first_pages,
        )
        self.last_total_pages = len(pages)
        self.last_selected_pages = [p.page for p in selected_pages]
        if len(selected_pages) < len(pages):
            sent_str = ", ".join(str(p) for p in self.last_selected_pages)
            self.last_page_selection_note = (
                f"sent pages [{sent_str}] ({len(selected_pages)}/{len(pages)}); "
                "NA values may be due to skipped pages"
            )
        else:
            self.last_page_selection_note = None

        prompt = self.build_prompt(model, selected_pages)
        json_schema = _LLMExtractionResponse.model_json_schema()

        tokens_in = 0
        tokens_out = 0
        llm_model: str | None = None
        parsed_entries: dict[str, tuple[Scalar, _LLMFieldEntry]] | None = None
        last_error: str = ""

        for _ in range(self.max_retries + 1):
            resp = self.llm.complete(
                prompt,
                json_schema=json_schema,
                temperature=self.temperature,
            )
            llm_model = resp.model
            tokens_in += resp.tokens_in
            tokens_out += resp.tokens_out
            try:
                parsed_entries = self._parse_and_validate(resp.text)
                break
            except (ValueError, ValidationError) as exc:
                last_error = str(exc)
                prompt = (
                    f"{prompt}\n\nYour previous answer was invalid ({last_error}). "
                    "Return valid JSON conforming to the schema."
                )

        if parsed_entries is None:
            raise ValueError(
                f"Extraction LLM output failed validation after {self.max_retries + 1} "
                f"attempts: {last_error}"
            )

        values: dict[str, ExtractedValue] = {}
        for spec in self.schema.fields:
            if spec.name not in parsed_entries:
                values[spec.name] = ExtractedValue.na(spec.name, source_file=source_file)
                continue
            coerced, entry = parsed_entries[spec.name]
            values[spec.name] = self._verify_entry(coerced, entry, spec, page_by_num, source_file)

        return ExtractionResult(
            model_id=model.model_id,
            source_file=source_file,
            values=values,
            llm_model=llm_model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_s=round(time.perf_counter() - start, 4),
        )

    def _parse_and_validate(self, raw_text: str) -> dict[str, tuple[Scalar, _LLMFieldEntry]]:
        payload = _LLMExtractionResponse.model_validate(json.loads(raw_text))
        known = {f.name: f for f in self.schema.fields}
        out: dict[str, tuple[Scalar, _LLMFieldEntry]] = {}
        for entry in payload.values:
            if entry.field not in known:
                raise ValueError(f"unknown schema field {entry.field!r}")
            if entry.field in out:
                raise ValueError(f"duplicate schema field {entry.field!r}")
            coerced = _coerce_value(
                entry.value,
                known[entry.field],
                allow_slash=entry.field in self.multi_value_fields,
            )
            out[entry.field] = (coerced, entry)
        return out

    @staticmethod
    def _verify_entry(
        value: Scalar,
        entry: _LLMFieldEntry,
        spec: FieldSpec,
        page_by_num: dict[int, PageContent],
        source_file: str,
    ) -> ExtractedValue:
        def _reject(reason: str) -> ExtractedValue:
            _logger.debug(
                "REJECT %s=%r  reason=%s  snippet=%r",
                spec.name,
                value,
                reason,
                (entry.snippet or "")[:120],
            )
            return ExtractedValue.na(spec.name, source_file=source_file)

        if value == NA:
            return ExtractedValue.na(spec.name, source_file=source_file)
        if entry.page is None or entry.page not in page_by_num:
            return _reject(f"page {entry.page!r} not in PDF")
        if not entry.snippet or not entry.snippet.strip():
            return _reject("empty snippet")
        page = page_by_num[entry.page]
        if not _snippet_on_page(entry.snippet, page):
            return _reject(f"snippet not found on page {entry.page}")
        if not _snippet_supports_value(value, spec, entry.snippet):
            return _reject(f"snippet does not support value {value!r} (type={spec.type.value})")
        return ExtractedValue(
            field=spec.name,
            value=value,
            unit=entry.unit if entry.unit is not None else spec.unit,
            source_file=source_file,
            page=entry.page,
            snippet=entry.snippet.strip(),
            confidence=entry.confidence,
            verified=False,
        )
