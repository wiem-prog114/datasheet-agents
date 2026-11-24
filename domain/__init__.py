"""Shared domain contract (Person A + Person B).

Pure Pydantic models and pure logic only: no I/O, no httpx, no PDF/LLM/search SDKs.
Changes here need both team members' approval.
"""

from domain.jobs import TERMINAL_STATUSES, JobStatus, next_status
from domain.models import (
    NA,
    CleanedModel,
    DatasheetCandidate,
    DownloadResult,
    ExtractedValue,
    ExtractionResult,
    JobState,
    LLMResponse,
    ModelRecord,
    PageContent,
    QualityReport,
    Severity,
    ValidationIssue,
)
from domain.schema import ExtractionSchema, FieldSpec, FieldType

__all__ = [
    "NA",
    "TERMINAL_STATUSES",
    "CleanedModel",
    "DatasheetCandidate",
    "DownloadResult",
    "ExtractedValue",
    "ExtractionResult",
    "ExtractionSchema",
    "FieldSpec",
    "FieldType",
    "JobState",
    "JobStatus",
    "LLMResponse",
    "ModelRecord",
    "PageContent",
    "QualityReport",
    "Severity",
    "ValidationIssue",
    "next_status",
]
