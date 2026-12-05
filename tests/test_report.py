from typer.testing import CliRunner

from adapters.sqlite_job_store import SQLiteJobStore
from domain.jobs import JobStatus
from domain.models import JobState
from orchestrator import cli


def test_report_from_fake_store(tmp_path, monkeypatch):
    def job(model, status, reason=None, **data):
        return JobState(
            model_id=model,
            manufacturer="Acme",
            model=model,
            status=status,
            last_error=reason,
            data=data,
        )

    extracted = {
        "tokens_in": 10,
        "tokens_out": 3,
        "latency_s": 1,
        "values": {"power": {"value": 80}},
    }
    issues = [
        {"field": "power", "model_id": "A", "severity": severity, "reason": reason}
        for severity, reason in [
            ("WARNING", "variant"),
            ("WARNING", "range"),
            ("ERROR", "bad quote"),
        ]
    ]

    class FakeStore:
        def list_jobs(self):
            return [
                job(
                    "A",
                    JobStatus.VALIDATED,
                    search_llm_tokens=4,
                    search_latency_s=2,
                    extraction=extracted,
                    validation={
                        "issues": issues,
                        "result": {
                            **extracted,
                            "values": {"power": {"value": "NA"}, "count": {"value": 0}},
                        },
                    },
                ),
                job("B", JobStatus.FAILED, "timeout", search_latency_s=0),
                job("C", JobStatus.NOT_FOUND, "no candidates"),
            ]

        def close(self):
            pass

    (tmp_path / "jobs.sqlite").touch()
    monkeypatch.setattr(cli, "SQLiteJobStore", lambda path, *, read_only: FakeStore())
    run = CliRunner().invoke(cli.app, ["report", "--data-dir", str(tmp_path)])
    assert run.exit_code == 0, run.exception
    assert "1/3 validated (33.3%)" in run.output
    text = (tmp_path / "report.md").read_text(encoding="utf-8")
    for expected in [
        "FAILED: 1",
        "PENDING: 0",
        "B: timeout",
        "C: no candidates",
        "count: 1/3",
        "power: 0/3",
        "WARNING values: 1",
        "ERROR values: 1",
        "A (power): variant",
        "A (power): range",
        "A (power): bad quote",
        "Total tokens: 17",
        "search: average 1.000, total 2.000",
        "extraction: average 1.000, total 1.000",
    ]:
        assert expected in text


def test_report_requires_existing_store_and_handles_empty_batch(tmp_path):
    args = ["report", "--data-dir", str(tmp_path)]
    assert CliRunner().invoke(cli.app, args).exit_code != 0
    db = tmp_path / "jobs.sqlite"
    assert not db.exists()
    SQLiteJobStore(db).close()
    before = db.read_bytes()
    run = CliRunner().invoke(cli.app, args)
    assert run.exit_code == 0, run.exception
    assert "0/0 validated (0.0%)" in run.output
    assert db.read_bytes() == before
