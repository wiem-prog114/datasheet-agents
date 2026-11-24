"""Typed data exchanged between agents.

Traceability rule (AGENTS.md): every extracted value carries value, unit,
source_file, page, verbatim snippet and confidence. A missing value is the
literal ``NA`` and never carries invented evidence.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from domain.jobs import JobStatus

NA = "NA"
"""Marker for a missing / not-found value. Never replaced by a guess."""

Scalar = str | int | float | bool


def _utcnow() -> datetime:
    return datetime.now(UTC)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --------------------------------------------------------------------------- input


class ModelRecord(_Frozen):
    """One raw row of the input CSV, exactly as read (no normalization)."""

    row_number: int = Field(ge=1, description="1-based data row index in the input file")
    manufacturer: str = Field(min_length=1)
    model: str = Field(min_length=1)
    ac_power_raw: str | None = None
    acceptance_valid_until_raw: str | None = None


class CleanedModel(_Frozen):
    """Normalized model produced by the CleaningAgent (no LLM)."""

    model_id: str = Field(min_length=1, description="Stable key, e.g. 'acme__sunmax-5000'")
    manufacturer: str
    model: str
    ac_power_w: float | None = Field(default=None, ge=0, description="AC power in watts")
    acceptance_valid_until: date | None = None
    family_key: str | None = Field(
        default=None, description="Models sharing one datasheet share this key"
    )
    source_row: int = Field(ge=1)


# --------------------------------------------------------------------- acquisition


class DatasheetCandidate(_Frozen):
    """A URL that may be the datasheet for a model (from search, then ranked)."""

    url: str = Field(min_length=1)
    title: str = ""
    snippet: str = ""
    domain: str = ""
    score: float | None = Field(default=None, ge=0, le=1, description="Ranking score, 0..1")
    reason: str | None = Field(default=None, description="Why the ranker chose this score")


class DownloadResult(_Frozen):
    """Outcome of one download. The handoff record from Person A to Person B."""

    url: str
    ok: bool
    file_path: str | None = None
    sha256: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    content_type: str | None = None
    downloaded_at: datetime = Field(default_factory=_utcnow)
    model_ids: tuple[str, ...] = Field(
        default=(), description="All models this file covers (family datasheets)"
    )
    error: str | None = None

    @model_validator(mode="after")
    def _check_consistency(self) -> DownloadResult:
        if self.ok and not (self.file_path and self.sha256):
            raise ValueError("successful download needs file_path and sha256")
        if not self.ok and not self.error:
            raise ValueError("failed download needs an error message")
        return self


# ------------------------------------------------------------------ understanding


class PageContent(_Frozen):
    """Text and tables of one PDF page (page numbers are 1-based)."""

    page: int = Field(ge=1)
    text: str = ""
    tables: list[list[list[str | None]]] = Field(default_factory=list)
    is_ocr: bool = False


class ExtractedValue(_Frozen):
    """One field value with its evidence.

    Either the value is ``NA`` (missing: no evidence required), or it is a real
    value and then source_file, page and a verbatim snippet are mandatory.
    ``verified`` is set by validation code once the snippet is found in the PDF.
    """

    field: str = Field(min_length=1)
    value: Scalar = NA
    unit: str | None = None
    source_file: str | None = None
    page: int | None = Field(default=None, ge=1)
    snippet: str | None = None
    confidence: float = Field(default=0.0, ge=0, le=1)
    verified: bool = False

    @property
    def is_na(self) -> bool:
        return self.value == NA

    @model_validator(mode="after")
    def _check_traceability(self) -> ExtractedValue:
        if self.is_na:
            if self.verified:
                raise ValueError("an NA value cannot be verified")
        elif not (self.source_file and self.page and self.snippet and self.snippet.strip()):
            raise ValueError(
                f"field '{self.field}': non-NA value requires source_file, page and snippet"
            )
        return self

    @classmethod
    def na(cls, field: str, source_file: str | None = None) -> ExtractedValue:
        """Build a missing value. Evidence is deliberately left empty."""
        return cls(field=field, value=NA, source_file=source_file, confidence=0.0)


class ExtractionResult(_Frozen):
    """All values extracted for one model from one datasheet."""

    model_id: str
    source_file: str
    values: dict[str, ExtractedValue] = Field(default_factory=dict)
    llm_model: str | None = None
    tokens_in: int = Field(default=0, ge=0)
    tokens_out: int = Field(default=0, ge=0)
    latency_s: float = Field(default=0.0, ge=0)

    @model_validator(mode="after")
    def _keys_match_fields(self) -> ExtractionResult:
        for key, val in self.values.items():
            if key != val.field:
                raise ValueError(f"values key '{key}' != ExtractedValue.field '{val.field}'")
        return self

    def missing_fields(self, expected: list[str]) -> list[str]:
        """Expected fields that are absent or NA."""
        return [f for f in expected if f not in self.values or self.values[f].is_na]


class Severity(StrEnum):
    WARNING = "WARNING"  # doubtful, needs manual check
    ERROR = "ERROR"  # value rejected (e.g. snippet not found -> set to NA)


class ValidationIssue(_Frozen):
    """A problem found by the ValidationAgent, always with a human-readable reason."""

    model_id: str
    field: str | None = None
    severity: Severity
    reason: str = Field(min_length=1)
    value: Scalar | None = None


# --------------------------------------------------------------------- job / LLM


class JobState(BaseModel):
    """Persistent state of one model's job (one job per CleanedModel)."""

    model_config = ConfigDict(extra="forbid")

    model_id: str = Field(min_length=1)
    manufacturer: str
    model: str
    status: JobStatus = JobStatus.PENDING
    last_good_status: JobStatus = Field(
        default=JobStatus.PENDING, description="Furthest successful step; retry resumes here"
    )
    attempts: int = Field(default=0, ge=0)
    last_error: str | None = None
    data: dict[str, Any] = Field(
        default_factory=dict, description="Step outputs (JSON-serializable), e.g. pdf path"
    )
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class LLMResponse(_Frozen):
    """Result of one LLM call (returned by the LLMProvider port)."""

    text: str
    model: str
    tokens_in: int = Field(default=0, ge=0)
    tokens_out: int = Field(default=0, ge=0)
    cached: bool = False


# ------------------------------------------------------------------------ report


class QualityReport(BaseModel):
    """Batch summary produced by the ReportAgent (no LLM)."""

    model_config = ConfigDict(extra="forbid")

    total_models: int = Field(ge=0)
    status_counts: dict[JobStatus, int] = Field(default_factory=dict)
    not_found: list[str] = Field(default_factory=list)
    failed_downloads: list[str] = Field(default_factory=list)
    to_check: list[ValidationIssue] = Field(default_factory=list)
    field_coverage: dict[str, float] = Field(
        default_factory=dict, description="Share of models with a non-NA value, 0..1"
    )
    tokens_in: int = Field(default=0, ge=0)
    tokens_out: int = Field(default=0, ge=0)
    cost_usd: float = Field(default=0.0, ge=0)
    agent_latency_s: dict[str, float] = Field(default_factory=dict)
    generated_at: datetime = Field(default_factory=_utcnow)

    @property
    def success_rate(self) -> float:
        if self.total_models == 0:
            return 0.0
        return self.status_counts.get(JobStatus.VALIDATED, 0) / self.total_models
