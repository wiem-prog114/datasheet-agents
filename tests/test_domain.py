import pytest
from pydantic import ValidationError

from domain import (
    NA,
    DownloadResult,
    ExtractedValue,
    ExtractionResult,
    JobStatus,
    QualityReport,
    ValidationIssue,
    next_status,
)
from domain.models import Severity
from domain.naming import datasheet_filename, looks_like_pdf


def _value(**kw):
    base = dict(
        field="rated_ac_power",
        value=5000,
        unit="W",
        source_file="Acme_SunMax-5000.pdf",
        page=1,
        snippet="Rated AC power: 5000 W",
        confidence=0.9,
    )
    return ExtractedValue(**(base | kw))


def test_extracted_value_with_full_evidence():
    v = _value()
    assert not v.is_na and v.page == 1 and not v.verified


@pytest.mark.parametrize("missing", ["source_file", "page", "snippet"])
def test_non_na_value_requires_evidence(missing):
    with pytest.raises(ValidationError, match="requires source_file, page and snippet"):
        _value(**{missing: None})


def test_blank_snippet_is_not_evidence():
    with pytest.raises(ValidationError):
        _value(snippet="   ")


def test_na_value_needs_no_evidence_and_cannot_be_verified():
    na = ExtractedValue.na("weight")
    assert na.value == NA and na.is_na and na.confidence == 0.0
    with pytest.raises(ValidationError):
        ExtractedValue(field="weight", value=NA, verified=True)


@pytest.mark.parametrize("conf", [-0.1, 1.1])
def test_confidence_bounds(conf):
    with pytest.raises(ValidationError):
        _value(confidence=conf)


def test_extracted_value_is_immutable():
    with pytest.raises(ValidationError):
        _value().value = 1  # type: ignore[misc]


def test_extraction_result_missing_fields_and_key_consistency():
    res = ExtractionResult(
        model_id="acme__sunmax-5000",
        source_file="Acme_SunMax-5000.pdf",
        values={"rated_ac_power": _value(), "weight": ExtractedValue.na("weight")},
    )
    assert res.missing_fields(["rated_ac_power", "weight", "phases"]) == ["weight", "phases"]
    with pytest.raises(ValidationError, match="values key"):
        ExtractionResult(model_id="m", source_file="f.pdf", values={"other": _value()})


def test_download_result_consistency():
    ok = DownloadResult(url="u", ok=True, file_path="a.pdf", sha256="ab", model_ids=("m1", "m2"))
    assert ok.model_ids == ("m1", "m2")
    with pytest.raises(ValidationError):
        DownloadResult(url="u", ok=True)
    with pytest.raises(ValidationError):
        DownloadResult(url="u", ok=False)


def test_job_status_happy_path():
    assert next_status(JobStatus.PENDING) is JobStatus.SEARCHED
    assert next_status(JobStatus.EXTRACTED) is JobStatus.VALIDATED
    assert next_status(JobStatus.VALIDATED) is None
    assert next_status(JobStatus.FAILED) is None


def test_quality_report_success_rate():
    issue = ValidationIssue(model_id="m", field="weight", severity=Severity.WARNING, reason="odd")
    rep = QualityReport(
        total_models=4,
        status_counts={JobStatus.VALIDATED: 3, JobStatus.NOT_FOUND: 1},
        to_check=[issue],
    )
    assert rep.success_rate == 0.75
    assert QualityReport(total_models=0).success_rate == 0.0


def test_naming_helpers():
    assert datasheet_filename("ACME Corp.", "SunMax 5000/A") == "ACME-Corp_SunMax-5000A.pdf"
    assert looks_like_pdf(b"%PDF-1.7\n...") and not looks_like_pdf(b"<!DOCTYPE html>")
