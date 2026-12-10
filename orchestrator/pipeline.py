"""Acquisition pipeline: CSV rows -> jobs -> search -> download, resumable via Storage.

Pipeline order lives ONLY here, as a registry ``status -> step``: a job in status S
is processed by the step registered for S. Adding an agent = new class + one
``register`` call. A step returns nothing; it records its outcome in the store
(advance / mark_failed / mark_not_found). Any exception becomes FAILED for that job
only, so one model's failure never stops the batch.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agents.cleaning import CleaningAgent, CleaningOutput
from agents.download import DownloadAgent
from agents.extraction import ExtractionAgent
from agents.search import SearchAgent
from agents.validation import ValidationAgent
from domain.jobs import JobStatus
from domain.models import (
    NA,
    CleanedModel,
    DatasheetCandidate,
    ExtractionResult,
    JobState,
    ModelRecord,
    PageContent,
)
from domain.schema import ExtractionSchema, FieldType
from ports.storage import Storage

Step = Callable[[JobState, CleanedModel], None]


class AcquisitionPipeline:
    def __init__(
        self,
        store: Storage,
        cleaning: CleaningAgent,
        search: SearchAgent,
        download: DownloadAgent,
        *,
        extractor: ExtractionAgent | None = None,
        validator: ValidationAgent | None = None,
        max_attempts: int = 3,
    ) -> None:
        self.store = store
        self.cleaning = cleaning
        self.search_agent = search
        self.download_agent = download
        self.extractor = extractor
        self.validator = validator
        self.max_attempts = max_attempts
        self.steps: dict[JobStatus, tuple[str, Step]] = {}
        self._pages_cache: dict[str, list[PageContent]] = {}
        # --- registration: pipeline order -----------------------------------
        self.register(JobStatus.PENDING, "search", self._search_step)
        self.register(JobStatus.SEARCHED, "download", self._download_step)
        if extractor is not None:
            self.register(JobStatus.DOWNLOADED, "extraction", self._extraction_step)
        if extractor is not None and validator is not None:
            self.register(JobStatus.EXTRACTED, "validation", self._validation_step)

    def register(self, status: JobStatus, name: str, step: Step) -> None:
        self.steps[status] = (name, step)

    # -- ingest ---------------------------------------------------------------

    def ingest(self, records: list[ModelRecord], limit: int | None = None) -> CleaningOutput:
        """Clean rows and create one job per model (existing jobs are left untouched).

        ``limit`` keeps only the first N cleaned models (demo / smoke runs).
        """
        out = self.cleaning.run(records)
        if limit is not None:
            out = out.model_copy(update={"models": out.models[:limit]})
        raw_by_row = {r.row_number: r for r in records}
        for m in out.models:
            raw = raw_by_row[m.source_row]
            self.store.create_job(
                JobState(
                    model_id=m.model_id,
                    manufacturer=m.manufacturer,
                    model=m.model,
                    data={
                        "cleaned": m.model_dump(mode="json"),
                        "raw": raw.model_dump(mode="json"),  # input preserved verbatim
                    },
                )
            )
        return out

    # -- run ------------------------------------------------------------------

    def run(self, only: list[str] | None = None) -> list[JobState]:
        """Process every resumable job (optionally only ``only`` model ids)."""
        self._seed_known_hashes()
        wanted = set(only) if only is not None else None
        finished: list[JobState] = []
        for job in self.store.resumable_jobs(self.max_attempts):
            if wanted is not None and job.model_id not in wanted:
                continue
            if job.status is JobStatus.FAILED:
                if job.last_good_status not in self.steps:
                    continue  # no registered step could make progress
                job = self.store.retry(job.model_id)  # resume from last good step
            elif job.status not in self.steps:
                continue  # e.g. DOWNLOADED while no extraction step is registered
            finished.append(self._run_job(job))
        return finished

    def _run_job(self, job: JobState) -> JobState:
        model = CleanedModel.model_validate(job.data["cleaned"])
        while job.status in self.steps:
            name, step = self.steps[job.status]
            before = job.status
            try:
                step(job, model)
            except Exception as exc:  # noqa: BLE001 - isolate one model's failure
                self.store.mark_failed(job.model_id, f"{name}: {type(exc).__name__}: {exc}")
            job = self.store.get_job(job.model_id)  # type: ignore[assignment]
            if job is None or job.status == before:
                break  # step made no progress: avoid an infinite loop
        return job

    # -- steps ------------------------------------------------------------------

    def _search_step(self, job: JobState, model: CleanedModel) -> None:
        out = self.search_agent.run(model)
        meta: dict[str, Any] = {
            "query": out.query,
            "ranked_by": out.ranked_by,
            "search_latency_s": out.latency_s,
            "search_llm_tokens": out.llm_tokens,
        }
        if not out.candidates:
            self.store.advance(job.model_id, JobStatus.PENDING, meta)  # keep metadata
            self.store.mark_not_found(job.model_id, "search returned no candidate")
            return
        meta["candidates"] = [c.model_dump(mode="json") for c in out.candidates]
        self.store.advance(job.model_id, JobStatus.SEARCHED, meta)

    def _download_step(self, job: JobState, model: CleanedModel) -> None:
        cands = [DatasheetCandidate.model_validate(c) for c in job.data.get("candidates", [])]
        out = self.download_agent.run(model, cands)
        meta: dict[str, Any] = {
            "download_latency_s": out.latency_s,
            "download_errors": out.errors,
        }
        if not out.ok or out.result is None:
            self.store.advance(job.model_id, JobStatus.SEARCHED, meta)
            self.store.mark_failed(job.model_id, "download: " + " | ".join(out.errors))
            return
        r = out.result
        meta |= {
            "datasheet_url": r.url,
            "pdf_path": r.file_path,
            "sha256": r.sha256,
            "size_bytes": r.size_bytes,
            "downloaded_at": r.downloaded_at.isoformat(),
            "duplicate_of": out.duplicate_of,
            "reused_existing": out.reused_existing,
        }
        self.store.advance(job.model_id, JobStatus.DOWNLOADED, meta)

    def _extraction_step(self, job: JobState, model: CleanedModel) -> None:
        assert self.extractor is not None
        pdf_path = self._pdf_path(job)
        start = time.perf_counter()
        pages = self._pages(pdf_path)
        ocr_warnings = list(self.extractor.last_ocr_warnings)
        result = self.extractor.run(model, pdf_path, pages=pages)
        meta: dict[str, Any] = {
            "extraction": result.model_dump(mode="json"),
            "extraction_tokens_in": result.tokens_in,
            "extraction_tokens_out": result.tokens_out,
            "extraction_latency_s": round(time.perf_counter() - start, 4),
            "pdf_pages_read": len(pages),
            "ocr_warnings": ocr_warnings,
            "page_selection_note": self.extractor.last_page_selection_note,
        }
        self.store.advance(job.model_id, JobStatus.EXTRACTED, meta)

    def _validation_step(self, job: JobState, model: CleanedModel) -> None:
        assert self.validator is not None
        raw_extraction = job.data.get("extraction")
        if not isinstance(raw_extraction, dict):
            raise ValueError("extraction data is missing; cannot validate")
        extraction = ExtractionResult.model_validate(raw_extraction)
        pdf_path = self._pdf_path(job)
        pages = self._pages(pdf_path)
        start = time.perf_counter()
        out = self.validator.run(extraction, model, pages)
        latency = round(time.perf_counter() - start, 4)
        issues = [issue.model_dump(mode="json") for issue in out.issues]
        field_status: dict[str, str] = {}
        for field, value in out.result.values.items():
            field_issues = [issue for issue in out.issues if issue.field == field]
            if any(issue.severity.value == "ERROR" for issue in field_issues):
                field_status[field] = "ERROR"
            elif any(issue.severity.value == "WARNING" for issue in field_issues):
                field_status[field] = "WARNING"
            elif value.value == NA:
                field_status[field] = "NA"
            else:
                field_status[field] = "OK"
        meta: dict[str, Any] = {
            "validation": {
                "values": {
                    field: value.model_dump(mode="json")
                    for field, value in out.result.values.items()
                },
                "issues": issues,
                "field_status": field_status,
                "latency_s": latency,
                "error_count": sum(1 for issue in out.issues if issue.severity.value == "ERROR"),
                "warning_count": sum(
                    1 for issue in out.issues if issue.severity.value == "WARNING"
                ),
            },
            "validation_latency_s": latency,
        }
        self.store.advance(job.model_id, JobStatus.VALIDATED, meta)

    def _pdf_path(self, job: JobState) -> Path:
        raw_path = job.data.get("pdf_path")
        if not raw_path:
            raise ValueError("no pdf_path recorded; download step did not complete")
        return Path(raw_path)

    def _pages(self, pdf_path: Path) -> list[PageContent]:
        """Read + OCR a PDF once per process; shared family datasheets are reused."""
        assert self.extractor is not None
        key = str(pdf_path.resolve())
        pages = self._pages_cache.get(key)
        if pages is None:
            pages = self.extractor.prepare_pages(pdf_path)
            self._pages_cache[key] = pages
        return pages

    def _seed_known_hashes(self) -> None:
        for j in self.store.list_jobs():
            sha, path = j.data.get("sha256"), j.data.get("pdf_path")
            if sha and path:
                self.download_agent.known_hashes.setdefault(sha, path)


ACQUISITION_COLUMNS = (
    "model_id",
    "manufacturer",
    "model",
    "ac_power_raw",
    "ac_power_w",
    "acceptance_valid_until",
    "family_key",
    "status",
    "attempts",
    "datasheet_url",
    "pdf_path",
    "sha256",
    "duplicate_of",
    "downloaded_at",
    "candidates_found",
    "ranked_by",
    "last_error",
)


def acquisition_rows(jobs: list[JobState]) -> list[dict[str, object]]:
    """Flat rows for the acquisition CSV (one per model)."""
    rows = []
    for j in jobs:
        cleaned = j.data.get("cleaned", {})
        d = j.data
        values: dict[str, object] = {
            "model_id": j.model_id,
            "manufacturer": j.manufacturer,
            "model": j.model,
            "ac_power_raw": d.get("raw", {}).get("ac_power_raw"),
            "ac_power_w": cleaned.get("ac_power_w"),
            "acceptance_valid_until": cleaned.get("acceptance_valid_until"),
            "family_key": cleaned.get("family_key"),
            "status": j.status.value,
            "attempts": j.attempts,
            "datasheet_url": d.get("datasheet_url"),
            "pdf_path": d.get("pdf_path"),
            "sha256": d.get("sha256"),
            "duplicate_of": d.get("duplicate_of"),
            "downloaded_at": d.get("downloaded_at"),
            "candidates_found": len(d.get("candidates", [])),
            "ranked_by": d.get("ranked_by"),
            "last_error": j.last_error,
        }
        rows.append({k: values[k] for k in ACQUISITION_COLUMNS})
    return rows


RESULTS_COLUMNS = (
    "model_id",
    "field",
    "value",
    "unit",
    "page",
    "snippet",
    "status",
    "reason",
    "source_file",
)

SUMMARY_COLUMNS = ("metric", "value")


def _final_values(job: JobState) -> dict[str, dict[str, Any]]:
    """Values after validation when present, otherwise raw extraction values."""
    extraction = job.data.get("extraction")
    if not isinstance(extraction, dict):
        return {}
    validation = job.data.get("validation")
    if isinstance(validation, dict) and isinstance(validation.get("values"), dict):
        return validation["values"]
    values = extraction.get("values")
    return values if isinstance(values, dict) else {}


def _field_issues(job: JobState) -> dict[str, list[dict[str, Any]]]:
    by_field: dict[str, list[dict[str, Any]]] = {}
    validation = job.data.get("validation")
    if not isinstance(validation, dict):
        return by_field
    for issue in validation.get("issues", []):
        if isinstance(issue, dict) and issue.get("field") is not None:
            by_field.setdefault(issue["field"], []).append(issue)
    return by_field


def result_rows(jobs: list[JobState]) -> list[dict[str, object]]:
    """Long-format rows: one per model and schema field, with validation status."""
    rows: list[dict[str, object]] = []
    for job in jobs:
        values = _final_values(job)
        if not values:
            continue
        issues_by_field = _field_issues(job)
        validation = job.data.get("validation")
        stored_status = validation.get("field_status", {}) if isinstance(validation, dict) else {}
        for field, value in values.items():
            issues = issues_by_field.get(field, [])
            status = stored_status.get(field)
            if status is None:
                severities = {issue.get("severity") for issue in issues}
                if "ERROR" in severities:
                    status = "ERROR"
                elif "WARNING" in severities:
                    status = "WARNING"
                elif value.get("value") == NA:
                    status = "NA"
                else:
                    status = "OK"
            rows.append(
                {
                    "model_id": job.model_id,
                    "field": field,
                    "value": value.get("value"),
                    "unit": value.get("unit"),
                    "page": value.get("page"),
                    "snippet": value.get("snippet"),
                    "status": status,
                    "reason": "; ".join(str(issue.get("reason", "")) for issue in issues),
                    "source_file": value.get("source_file"),
                }
            )
    return rows


def summary_rows(jobs: list[JobState]) -> list[dict[str, object]]:
    """Metric/value rows for the Excel summary sheet (deterministic order)."""
    rows: list[dict[str, object]] = []

    def add(metric: str, value: object) -> None:
        rows.append({"metric": metric, "value": value})

    status_counts = Counter(job.status.value for job in jobs)
    add("total_models", len(jobs))
    for status in JobStatus:
        add(f"status.{status.value}", status_counts.get(status.value, 0))

    extracted = [job for job in jobs if isinstance(job.data.get("extraction"), dict)]
    add("models_extracted", len(extracted))
    add("models_validated", sum(1 for job in jobs if job.status is JobStatus.VALIDATED))
    add("models_not_found", status_counts.get(JobStatus.NOT_FOUND.value, 0))
    add("models_failed", status_counts.get(JobStatus.FAILED.value, 0))
    add("datasheets_with_file", sum(1 for job in jobs if job.data.get("pdf_path")))
    add("shared_datasheets", sum(1 for job in jobs if job.data.get("duplicate_of")))

    present: dict[str, int] = {}
    for job in extracted:
        for field, value in _final_values(job).items():
            present.setdefault(field, 0)
            if value.get("value") != NA:
                present[field] += 1
    for field, count in present.items():
        add(f"field.{field}.present", count)
        add(f"field.{field}.coverage", round(count / len(extracted), 3) if extracted else 0.0)

    validation_errors = 0
    validation_warnings = 0
    for job in jobs:
        validation = job.data.get("validation")
        if not isinstance(validation, dict):
            continue
        validation_errors += int(validation.get("error_count", 0))
        validation_warnings += int(validation.get("warning_count", 0))
    add("validation.errors", validation_errors)
    add("validation.warnings", validation_warnings)

    add(
        "tokens.extraction_in",
        sum(int(job.data.get("extraction_tokens_in", 0)) for job in jobs),
    )
    add(
        "tokens.extraction_out",
        sum(int(job.data.get("extraction_tokens_out", 0)) for job in jobs),
    )
    add("tokens.search", sum(int(job.data.get("search_llm_tokens", 0)) for job in jobs))
    add(
        "latency.search_s",
        round(sum(float(job.data.get("search_latency_s", 0)) for job in jobs), 3),
    )
    add(
        "latency.download_s",
        round(sum(float(job.data.get("download_latency_s", 0)) for job in jobs), 3),
    )
    add(
        "latency.extraction_s",
        round(sum(float(job.data.get("extraction_latency_s", 0)) for job in jobs), 3),
    )
    add(
        "latency.validation_s",
        round(sum(float(job.data.get("validation_latency_s", 0)) for job in jobs), 3),
    )
    return rows


# --------------------------------------------------------- wide Excel template

_MPPT_COLUMN_PREFIXES = ("IdcMaxMppt", "IscMaxMppt", "NbEntreesMppt")
_CSV_COLUMNS = ("Marque", "Reference", "PuissanceAcW", "DateFinValidite")


def _template_cell(value: Any, field_type: FieldType) -> Any:
    """Convert a stored value to an Excel cell, keeping unsupported values blank."""
    if value is None or value == NA:
        return None
    if field_type in (FieldType.NUMBER, FieldType.INTEGER):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None  # e.g. a slash pair such as "230/400": choose nothing
        if field_type is FieldType.INTEGER and isinstance(value, float):
            return int(value) if value.is_integer() else None
        return value
    if field_type is FieldType.DATE:
        return value.isoformat() if hasattr(value, "isoformat") else value
    return value


def _mppt_values(row: dict[str, Any], index: int) -> tuple[Any, ...]:
    return tuple(row.get(f"{prefix}{index}") for prefix in _MPPT_COLUMN_PREFIXES)


def _clear_mppt(row: dict[str, Any], index: int) -> None:
    for prefix in _MPPT_COLUMN_PREFIXES:
        row.pop(f"{prefix}{index}", None)


def _collapse_identical_mppts(row: dict[str, Any]) -> None:
    """Apply the template rule: identical MPPTs are stored once, in Mppt1 columns.

    The import expands Mppt1 to the following MPPTs. MPPT 2..4 are therefore only
    written when their values differ from MPPT 1 (or when MPPT 1 is unknown).
    """
    declared = row.get("NbMppt")
    if isinstance(declared, bool) or not isinstance(declared, int) or declared < 1:
        declared = max(
            (i for i in range(1, 5) if any(v is not None for v in _mppt_values(row, i))),
            default=1,
        )
    for index in range(2, 5):
        if index > declared:
            _clear_mppt(row, index)

    base = _mppt_values(row, 1)
    if not any(v is not None for v in base):
        return
    if all(_mppt_values(row, index) == base for index in range(2, declared + 1)):
        for index in range(2, 5):
            _clear_mppt(row, index)


def template_rows(jobs: list[JobState], schema: ExtractionSchema) -> list[dict[str, Any]]:
    """Wide rows keyed by the exact Excel template headers.

    Manufacturer, reference, AC power and validity date come from the input CSV
    (via the CleaningAgent), never from the LLM. Extracted values are added only
    when the schema field declares a template ``column``; NA stays blank.
    """
    mapped = [(spec.column, spec) for spec in schema.fields if spec.column]
    if len({column for column, _ in mapped}) != len(mapped):
        raise ValueError("several schema fields map to the same template column")

    rows: list[dict[str, Any]] = []
    for job in jobs:
        cleaned = job.data.get("cleaned", {})
        values = _final_values(job)
        row: dict[str, Any] = {
            "Marque": cleaned.get("manufacturer") or job.manufacturer,
            "Reference": cleaned.get("model") or job.model,
            "PuissanceAcW": cleaned.get("ac_power_w"),
        }
        valid_until = cleaned.get("acceptance_valid_until")
        row["DateFinValidite"] = (
            valid_until.isoformat() if hasattr(valid_until, "isoformat") else valid_until
        )
        for column, spec in mapped:
            if column in _CSV_COLUMNS:
                continue
            entry = values.get(spec.name)
            if not isinstance(entry, dict):
                continue
            cell = _template_cell(entry.get("value"), spec.type)
            if cell is not None:
                row[column] = cell
        _collapse_identical_mppts(row)
        rows.append(row)
    return rows
