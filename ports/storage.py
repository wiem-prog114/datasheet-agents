from collections.abc import Iterable
from typing import Any, Protocol, runtime_checkable

from domain.jobs import JobStatus
from domain.models import JobState


@runtime_checkable
class Storage(Protocol):
    """Persistent job store. Makes the pipeline resumable and idempotent.

    Semantics every implementation must honour:
    - ``create_job`` never overwrites an existing job (re-running the batch is safe).
    - ``advance`` records a successful step: status and last_good_status move forward.
    - ``mark_failed`` keeps last_good_status, so ``retry`` resumes from there.
    """

    def create_job(self, job: JobState) -> JobState:
        """Insert if absent; return the stored job (existing one if already present)."""
        ...

    def get_job(self, model_id: str) -> JobState | None: ...

    def list_jobs(self, statuses: Iterable[JobStatus] | None = None) -> list[JobState]: ...

    def advance(
        self, model_id: str, status: JobStatus, data: dict[str, Any] | None = None
    ) -> JobState:
        """Mark a step done; merge ``data`` into the job's data."""
        ...

    def mark_failed(self, model_id: str, error: str) -> JobState:
        """Set FAILED, increment attempts, store the error."""
        ...

    def mark_not_found(self, model_id: str, reason: str) -> JobState: ...

    def resumable_jobs(self, max_attempts: int) -> list[JobState]:
        """Jobs needing work: non-terminal, non-failed jobs, plus FAILED jobs with
        attempts < max_attempts."""
        ...

    def retry(self, model_id: str) -> JobState:
        """Move a FAILED job back to its last_good_status."""
        ...
