import csv
from pathlib import Path

import pytest
from typer.testing import CliRunner

from adapters.csv_input import read_models
from adapters.mock_downloader import MockDownloader
from adapters.mock_search import MockSearchProvider
from adapters.sqlite_job_store import SQLiteJobStore
from agents.cleaning import CleaningAgent
from agents.download import DownloadAgent
from agents.search import SearchAgent
from domain import JobStatus
from orchestrator.cli import app
from orchestrator.pipeline import AcquisitionPipeline, acquisition_rows


@pytest.fixture
def env(samples_dir: Path, tmp_path: Path):
    store = SQLiteJobStore(tmp_path / "jobs.sqlite")
    search = MockSearchProvider(samples_dir)
    dl = MockDownloader(samples_dir)

    def make(downloader=dl):
        return AcquisitionPipeline(
            store,
            CleaningAgent(),
            SearchAgent(search),
            DownloadAgent(downloader, tmp_path / "pdfs"),
            max_attempts=2,
        )

    yield make, store, search, dl, samples_dir
    store.close()


def test_three_models_end_to_end(env):
    make, store, *_, samples = env
    p = make()
    cleaned = p.ingest(read_models(samples / "models_sample.csv"), limit=3)
    p.run()
    states = {j.model_id: j for j in store.list_jobs()}
    assert len(states) == 3
    assert states["acme__sunmax-5000"].status is JobStatus.DOWNLOADED
    assert Path(states["acme__sunmax-5000"].data["pdf_path"]).name == "Acme_SunMax-5000.pdf"
    assert states["volta__vt-3000"].status is JobStatus.DOWNLOADED
    assert states["volta__vt-4000"].status is JobStatus.NOT_FOUND
    assert [m.model_id for m in cleaned.models] == list(states)

    rows = acquisition_rows(store.list_jobs())
    assert rows[0]["ac_power_w"] == 5000.0 and rows[0]["candidates_found"] == 1
    assert rows[0]["ac_power_raw"] == "5 kW"  # raw input preserved next to normalized value
    assert rows[2]["last_error"] == "search returned no candidate"


def test_kva_input_keeps_raw_and_leaves_watts_missing(env):
    make, store, *_, samples = env
    p = make()
    records = read_models(samples / "models_sample.csv")
    out = p.ingest(records)  # includes 'Ghost 1;1,5 kVA'
    assert any("apparent power" in w for w in out.warnings)
    ghost = store.get_job("nobody__ghost-1")
    assert ghost.data["raw"]["ac_power_raw"] == "1,5 kVA"
    assert ghost.data["cleaned"]["ac_power_w"] is None
    [row] = [r for r in acquisition_rows(store.list_jobs()) if r["model_id"] == "nobody__ghost-1"]
    assert (row["ac_power_raw"], row["ac_power_w"]) == ("1,5 kVA", None)


def test_rerun_is_idempotent(env):
    make, store, search, dl, samples = env
    records = read_models(samples / "models_sample.csv")
    p = make()
    p.ingest(records, limit=2)
    p.run()
    n_queries, n_downloads = len(search.queries), len(dl.downloaded)
    p2 = make()
    p2.ingest(records, limit=2)
    assert p2.run() == []  # nothing left to do
    assert (len(search.queries), len(dl.downloaded)) == (n_queries, n_downloads)


def test_failure_is_isolated_and_retry_resumes_after_search(env):
    make, store, search, dl, samples = env

    class Broken:
        def download(self, url, dest):
            raise RuntimeError("network down")

    records = read_models(samples / "models_sample.csv")
    p = make(Broken())
    p.ingest(records, limit=2)
    p.run()
    jobs = store.list_jobs()
    assert all(j.status is JobStatus.FAILED for j in jobs)  # both tried, batch not stopped
    assert all(j.last_good_status is JobStatus.SEARCHED for j in jobs)
    assert "network down" in jobs[0].last_error
    n_queries = len(search.queries)

    make().run()  # healthy downloader: resume from SEARCHED
    assert all(j.status is JobStatus.DOWNLOADED for j in store.list_jobs())
    assert len(search.queries) == n_queries  # search not redone

    p_broken = make(Broken())
    p_broken.run()  # nothing resumable left
    assert all(j.attempts == 1 for j in store.list_jobs())


def test_max_attempts_stops_retrying(env):
    make, store, _, _, samples = env

    class Broken:
        def download(self, url, dest):
            raise RuntimeError("boom")

    p = make(Broken())
    p.ingest(read_models(samples / "models_sample.csv"), limit=1)
    p.run()
    p.run()
    assert store.list_jobs()[0].attempts == 2
    assert p.run() == []  # max_attempts=2 reached


def test_cli_acquire_demo(samples_dir: Path, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SEARCH_PROVIDER", "mock")
    monkeypatch.chdir(tmp_path)  # no stray .env picked up from the repo
    out = tmp_path / "acq.csv"
    args = [
        "acquire",
        "--input",
        str(samples_dir / "models_sample.csv"),
        "--limit",
        "3",
        "--data-dir",
        str(tmp_path / "data"),
        "--samples-dir",
        str(samples_dir),
        "--out",
        str(out),
    ]
    res = CliRunner().invoke(app, args)
    assert res.exit_code == 0, res.output
    with out.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter=";"))
    assert [r["status"] for r in rows] == ["DOWNLOADED", "DOWNLOADED", "NOT_FOUND"]
    assert Path(rows[0]["pdf_path"]).is_file()

    again = CliRunner().invoke(app, args)  # resume: no error, same result
    assert again.exit_code == 0 and "DOWNLOADED" in again.output

    st = CliRunner().invoke(app, ["status", "--data-dir", str(tmp_path / "data")])
    assert "NOT_FOUND" in st.output


def test_cli_rejects_unimplemented_search_provider(samples_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("SEARCH_PROVIDER", "bing")
    monkeypatch.chdir(tmp_path)
    res = CliRunner().invoke(
        app,
        [
            "acquire",
            "--input",
            str(samples_dir / "models_sample.csv"),
            "--data-dir",
            str(tmp_path / "d"),
        ],
    )
    assert res.exit_code != 0
