"""Job lifecycle states (pure logic, no I/O).

Happy path: PENDING -> SEARCHED -> DOWNLOADED -> EXTRACTED -> VALIDATED.
FAILED and NOT_FOUND can be entered from any step. A FAILED job remembers its
last successful status so a retry resumes there instead of redoing finished steps.
"""

from enum import StrEnum


class JobStatus(StrEnum):
    PENDING = "PENDING"
    SEARCHED = "SEARCHED"
    DOWNLOADED = "DOWNLOADED"
    EXTRACTED = "EXTRACTED"
    VALIDATED = "VALIDATED"
    FAILED = "FAILED"
    NOT_FOUND = "NOT_FOUND"


# Ordered happy path; index = progress.
PIPELINE_ORDER: tuple[JobStatus, ...] = (
    JobStatus.PENDING,
    JobStatus.SEARCHED,
    JobStatus.DOWNLOADED,
    JobStatus.EXTRACTED,
    JobStatus.VALIDATED,
)

# Statuses that never need more work (NOT_FOUND is final: no datasheet exists).
TERMINAL_STATUSES: frozenset[JobStatus] = frozenset({JobStatus.VALIDATED, JobStatus.NOT_FOUND})


def next_status(status: JobStatus) -> JobStatus | None:
    """Return the next happy-path status, or None if `status` is not on it or is last."""
    if status not in PIPELINE_ORDER:
        return None
    idx = PIPELINE_ORDER.index(status)
    return PIPELINE_ORDER[idx + 1] if idx + 1 < len(PIPELINE_ORDER) else None
