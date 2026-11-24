from pathlib import Path

import pytest

from adapters.sqlite_job_store import SQLiteJobStore
from domain import JobState, JobStatus
from ports import Storage


def _job(mid: str = "acme__sunmax-5000") -> JobState:
    return JobState(model_id=mid, manufacturer="Acme", model="SunMax 5000")


@pytest.fixture
def store(tmp_path: Path):
    s = SQLiteJobStore(tmp_path / "jobs.sqlite")
    yield s
    s.close()


def test_implements_port(store):
    assert isinstance(store, Storage)


def test_create_is_idempotent(store):
    store.create_job(_job())
    store.advance("acme__sunmax-5000", JobStatus.SEARCHED)
    again = store.create_job(_job())  # re-running the batch must not reset progress
    assert again.status is JobStatus.SEARCHED
    assert len(store.list_jobs()) == 1


def test_state_persists_across_reopen(tmp_path: Path):
    db = tmp_path / "jobs.sqlite"
    s1 = SQLiteJobStore(db)
    s1.create_job(_job())
    s1.advance("acme__sunmax-5000", JobStatus.SEARCHED, {"url": "mock://samples/a.pdf"})
    s1.advance("acme__sunmax-5000", JobStatus.DOWNLOADED, {"pdf": "data/pdfs/a.pdf"})
    s1.close()

    s2 = SQLiteJobStore(db)
    job = s2.get_job("acme__sunmax-5000")
    s2.close()
    assert job is not None
    assert job.status is JobStatus.DOWNLOADED
    assert job.data == {"url": "mock://samples/a.pdf", "pdf": "data/pdfs/a.pdf"}
    assert job.updated_at.tzinfo is not None


def test_failure_then_retry_resumes_from_last_good_step(store):
    store.create_job(_job())
    store.advance("acme__sunmax-5000", JobStatus.SEARCHED)
    store.advance("acme__sunmax-5000", JobStatus.DOWNLOADED)
    failed = store.mark_failed("acme__sunmax-5000", "LLM timeout")
    assert failed.status is JobStatus.FAILED and failed.attempts == 1
    assert failed.last_good_status is JobStatus.DOWNLOADED

    resumed = store.retry("acme__sunmax-5000")
    assert resumed.status is JobStatus.DOWNLOADED  # download is not redone
    assert resumed.attempts == 1 and resumed.last_error == "LLM timeout"
    assert store.advance("acme__sunmax-5000", JobStatus.EXTRACTED).last_error is None


def test_retry_only_failed(store):
    store.create_job(_job())
    with pytest.raises(ValueError):
        store.retry("acme__sunmax-5000")
    with pytest.raises(KeyError):
        store.mark_failed("unknown", "x")


def test_advance_rejects_non_pipeline_status(store):
    store.create_job(_job())
    with pytest.raises(ValueError):
        store.advance("acme__sunmax-5000", JobStatus.FAILED)


def test_resumable_jobs_and_status_filter(store):
    for mid in ("done", "ghost", "flaky", "dead", "fresh"):
        store.create_job(_job(mid))
    for st in (JobStatus.SEARCHED, JobStatus.DOWNLOADED, JobStatus.EXTRACTED, JobStatus.VALIDATED):
        store.advance("done", st)
    store.mark_not_found("ghost", "no datasheet found")
    store.mark_failed("flaky", "timeout")
    for _ in range(3):
        store.mark_failed("dead", "captcha")

    resumable = {j.model_id for j in store.resumable_jobs(max_attempts=3)}
    assert resumable == {"flaky", "fresh"}  # one model's failure never blocks others
    assert [j.model_id for j in store.list_jobs([JobStatus.NOT_FOUND])] == ["ghost"]
    assert store.get_job("ghost").last_error == "no datasheet found"
