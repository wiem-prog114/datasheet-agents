"""Acquisition pipeline: CSV rows -> jobs -> search -> download, resumable via Storage.

Pipeline order lives ONLY here, as a registry ``status -> step``: a job in status S
is processed by the step registered for S. Adding an agent = new class + one
``register`` call. A step returns nothing; it records its outcome in the store
(advance / mark_failed / mark_not_found). Any exception becomes FAILED for that job
only, so one model's failure never stops the batch.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agents.cleaning import CleaningAgent, CleaningOutput
from agents.download import DownloadAgent
from agents.search import SearchAgent
from domain.jobs import JobStatus
from domain.models import CleanedModel, DatasheetCandidate, JobState, ModelRecord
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
        max_attempts: int = 3,
    ) -> None:
        self.store = store
        self.cleaning = cleaning
        self.search_agent = search
        self.download_agent = download
        self.max_attempts = max_attempts
        self.steps: dict[JobStatus, tuple[str, Step]] = {}
        # --- registration: pipeline order -----------------------------------
        self.register(JobStatus.PENDING, "search", self._search_step)
        self.register(JobStatus.SEARCHED, "download", self._download_step)
        # Phase 2+: DOWNLOADED -> extraction, EXTRACTED -> validation (Person B).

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

    def _seed_known_hashes(self) -> None:
        for j in self.store.list_jobs([JobStatus.DOWNLOADED]):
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
