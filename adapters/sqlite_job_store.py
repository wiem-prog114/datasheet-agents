"""SQLite implementation of the Storage port (SQLAlchemy 2.x ORM)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, String, Text, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from domain.jobs import PIPELINE_ORDER, TERMINAL_STATUSES, JobStatus
from domain.models import JobState


class _Base(DeclarativeBase):
    pass


class _JobRow(_Base):
    __tablename__ = "jobs"

    model_id: Mapped[str] = mapped_column(String, primary_key=True)
    manufacturer: Mapped[str] = mapped_column(String)
    model: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, index=True)
    last_good_status: Mapped[str] = mapped_column(String)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


def _utc(dt: datetime) -> datetime:
    # SQLite drops tzinfo; everything is stored as UTC.
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _to_state(row: _JobRow) -> JobState:
    return JobState(
        model_id=row.model_id,
        manufacturer=row.manufacturer,
        model=row.model,
        status=JobStatus(row.status),
        last_good_status=JobStatus(row.last_good_status),
        attempts=row.attempts,
        last_error=row.last_error,
        data=dict(row.data or {}),
        created_at=_utc(row.created_at),
        updated_at=_utc(row.updated_at),
    )


class SQLiteJobStore:
    """Job store backed by one SQLite file (or ``:memory:``)."""

    def __init__(self, db_path: Path | str, *, read_only: bool = False) -> None:
        if read_only:
            uri = Path(db_path).resolve().as_uri()
            self._engine = create_engine(f"sqlite:///{uri}?mode=ro&uri=true")
            return
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._engine = create_engine(f"sqlite:///{db_path}")
        _Base.metadata.create_all(self._engine)

    def close(self) -> None:
        self._engine.dispose()

    # -- Storage port -------------------------------------------------------

    def create_job(self, job: JobState) -> JobState:
        with Session(self._engine) as s, s.begin():
            existing = s.get(_JobRow, job.model_id)
            if existing is not None:
                return _to_state(existing)
            row = _JobRow(
                model_id=job.model_id,
                manufacturer=job.manufacturer,
                model=job.model,
                status=job.status.value,
                last_good_status=job.last_good_status.value,
                attempts=job.attempts,
                last_error=job.last_error,
                data=dict(job.data),
                created_at=job.created_at.astimezone(UTC).replace(tzinfo=None),
                updated_at=job.updated_at.astimezone(UTC).replace(tzinfo=None),
            )
            s.add(row)
            s.flush()
            return _to_state(row)

    def get_job(self, model_id: str) -> JobState | None:
        with Session(self._engine) as s:
            row = s.get(_JobRow, model_id)
            return _to_state(row) if row else None

    def list_jobs(self, statuses: Iterable[JobStatus] | None = None) -> list[JobState]:
        stmt = select(_JobRow).order_by(_JobRow.created_at, _JobRow.model_id)
        if statuses is not None:
            stmt = stmt.where(_JobRow.status.in_([st.value for st in statuses]))
        with Session(self._engine) as s:
            return [_to_state(r) for r in s.scalars(stmt)]

    def advance(
        self, model_id: str, status: JobStatus, data: dict[str, Any] | None = None
    ) -> JobState:
        if status not in PIPELINE_ORDER:
            raise ValueError(f"advance() only accepts happy-path statuses, got {status}")
        with Session(self._engine) as s, s.begin():
            row = self._require(s, model_id)
            row.status = status.value
            # last_good_status never moves backwards (idempotent re-runs).
            if PIPELINE_ORDER.index(status) >= PIPELINE_ORDER.index(
                JobStatus(row.last_good_status)
            ):
                row.last_good_status = status.value
            row.last_error = None
            if data:
                row.data = {**(row.data or {}), **data}
            row.updated_at = _now()
            return _to_state(row)

    def mark_failed(self, model_id: str, error: str) -> JobState:
        with Session(self._engine) as s, s.begin():
            row = self._require(s, model_id)
            row.status = JobStatus.FAILED.value
            row.attempts += 1
            row.last_error = error
            row.updated_at = _now()
            return _to_state(row)

    def mark_not_found(self, model_id: str, reason: str) -> JobState:
        with Session(self._engine) as s, s.begin():
            row = self._require(s, model_id)
            row.status = JobStatus.NOT_FOUND.value
            row.last_error = reason
            row.updated_at = _now()
            return _to_state(row)

    def resumable_jobs(self, max_attempts: int) -> list[JobState]:
        return [
            j
            for j in self.list_jobs()
            if j.status not in TERMINAL_STATUSES
            and (j.status != JobStatus.FAILED or j.attempts < max_attempts)
        ]

    def retry(self, model_id: str) -> JobState:
        with Session(self._engine) as s, s.begin():
            row = self._require(s, model_id)
            if row.status != JobStatus.FAILED.value:
                raise ValueError(f"job {model_id} is {row.status}, not FAILED")
            row.status = row.last_good_status
            row.updated_at = _now()
            return _to_state(row)

    # -- helpers ------------------------------------------------------------

    @staticmethod
    def _require(s: Session, model_id: str) -> _JobRow:
        row = s.get(_JobRow, model_id)
        if row is None:
            raise KeyError(f"unknown job: {model_id}")
        return row


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)
