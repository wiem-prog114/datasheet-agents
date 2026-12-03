import csv
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from adapters.csv_input import read_models
from adapters.gemini_llm import GeminiLLMProvider
from adapters.mock_downloader import MockDownloader
from adapters.mock_search import MockSearchProvider
from adapters.sqlite_job_store import SQLiteJobStore
from agents.cleaning import CleaningAgent
from agents.download import DownloadAgent
from agents.search import SearchAgent
from domain import DatasheetCandidate, JobStatus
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


@pytest.fixture
def cli_env(monkeypatch):
    monkeypatch.setattr("orchestrator.cli.load_dotenv", lambda **kwargs: None)
    monkeypatch.setattr(
        GeminiLLMProvider, "_make_client", Mock(side_effect=AssertionError("Use a fake client"))
    )
    monkeypatch.setenv("SEARCH_PROVIDER", "mock")
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("LLM_API_KEY", "fake-cli-key")


@pytest.fixture
def cli_args(samples_dir, tmp_path, cli_env):
    return [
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
        str(tmp_path / "acq.csv"),
    ]


@pytest.mark.parametrize("flags", [[], ["--no-llm"]])
def test_cli_acquire_demo(cli_args, tmp_path, monkeypatch, flags):
    factory = Mock(side_effect=AssertionError("Gemini must stay disabled"))
    monkeypatch.setattr(GeminiLLMProvider, "from_settings", factory)
    args = cli_args + flags
    res = CliRunner().invoke(app, args)
    assert res.exit_code == 0, res.output
    with (tmp_path / "acq.csv").open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter=";"))
    assert [r["status"] for r in rows] == ["DOWNLOADED", "DOWNLOADED", "NOT_FOUND"]
    assert all(r["ranked_by"] == "heuristic" for r in rows)
    assert Path(rows[0]["pdf_path"]).is_file()

    again = CliRunner().invoke(app, args)  # resume: no error, same result
    assert again.exit_code == 0 and "DOWNLOADED" in again.output
    factory.assert_not_called()

    st = CliRunner().invoke(app, ["status", "--data-dir", str(tmp_path / "data")])
    assert "NOT_FOUND" in st.output


def test_cli_rejects_unimplemented_search_provider(cli_args, monkeypatch):
    monkeypatch.setenv("SEARCH_PROVIDER", "bing")
    res = CliRunner().invoke(app, cli_args)
    assert res.exit_code == 2
    assert "SEARCH_PROVIDER" in res.output


@pytest.mark.parametrize("variable", ["LLM_MODEL", "LLM_API_KEY", "LLM_PROVIDER"])
def test_cli_reports_invalid_gemini_settings(cli_args, tmp_path, monkeypatch, variable):
    monkeypatch.setenv(variable, "" if variable != "LLM_PROVIDER" else "fake-private-value")
    res = CliRunner().invoke(app, cli_args + ["--llm"])
    assert res.exit_code == 2
    assert variable in res.output and "--no-llm" in res.output
    assert "fake-private-value" not in res.output
    assert not (tmp_path / "data" / "jobs.sqlite").exists()


def test_cli_hides_sdk_initialization_details(cli_args, monkeypatch):
    monkeypatch.setattr(
        GeminiLLMProvider, "_make_client", Mock(side_effect=RuntimeError("fake-cli-key"))
    )
    res = CliRunner().invoke(app, cli_args + ["--llm"])
    assert res.exit_code == 2
    assert "Could not initialize the Gemini client" in res.output
    assert "fake-cli-key" not in res.output


@pytest.fixture
def fake_gemini(monkeypatch):
    def install(*outcomes):
        usage = SimpleNamespace(prompt_token_count=7, candidates_token_count=3)
        generate = Mock(
            side_effect=[
                SimpleNamespace(text=outcome, usage_metadata=usage)
                if isinstance(outcome, str)
                else outcome
                for outcome in outcomes
            ]
        )
        client = SimpleNamespace(models=SimpleNamespace(generate_content=generate))
        monkeypatch.setattr(GeminiLLMProvider, "_make_client", Mock(return_value=client))
        return generate

    return install


def _saved_jobs(tmp_path):
    store = SQLiteJobStore(tmp_path / "data" / "jobs.sqlite")
    try:
        return store.list_jobs()
    finally:
        store.close()


def test_cli_candidate_limit_and_resume(cli_args, tmp_path, monkeypatch, samples_dir):
    urls = [
        *(f"mock://samples/missing-{i}.pdf" for i in range(4)),
        "mock://samples/Acme_SunMax-5000.pdf",
    ]
    search = Mock()
    search.search.return_value = [
        DatasheetCandidate(url=url, title="Acme SunMax 5000 datasheet") for url in urls
    ]
    dl = Mock(wraps=MockDownloader(samples_dir))
    monkeypatch.setattr("orchestrator.cli.build_search", lambda *args: search)
    monkeypatch.setattr("orchestrator.cli.build_downloader", lambda *args: dl)
    args = cli_args + ["--limit", "1"]

    first = CliRunner().invoke(app, args + ["--max-candidates", "2"])
    assert first.exit_code == 0, first.output
    [failed] = _saved_jobs(tmp_path)
    assert failed.status is JobStatus.FAILED
    assert failed.last_good_status is JobStatus.SEARCHED
    assert dl.download.call_count == 2
    assert failed.data["download_errors"] == [f"{url}: HTTP 404: not found" for url in urls[:2]]
    search.search.assert_called_once()

    dl.reset_mock()
    resumed = CliRunner().invoke(app, args)  # default six, stored search candidates
    assert resumed.exit_code == 0, resumed.output
    [downloaded] = _saved_jobs(tmp_path)
    assert downloaded.status is JobStatus.DOWNLOADED
    assert [call.args[0] for call in dl.download.call_args_list] == urls
    assert downloaded.data["download_errors"] == [f"{url}: HTTP 404: not found" for url in urls[:4]]
    assert downloaded.data["candidates"] == failed.data["candidates"]
    search.search.assert_called_once()

    dl.reset_mock()
    again = CliRunner().invoke(app, args + ["--max-candidates", "2"])
    assert again.exit_code == 0, again.output
    dl.download.assert_not_called()
    search.search.assert_called_once()
    assert _saved_jobs(tmp_path) == [downloaded]


def test_cli_rejects_zero_max_candidates(cli_args):
    res = CliRunner().invoke(app, cli_args + ["--max-candidates", "0"])
    assert res.exit_code == 2
    assert "--max-candidates" in res.output


def test_cli_gemini_retry_and_resume(cli_args, tmp_path, monkeypatch, fake_gemini):
    ranking = '{"ranking": [{"index": 0, "score": 0.8, "reason": "fake Gemini ranking"}]}'
    generate = fake_gemini("not JSON", ranking, ranking)
    with monkeypatch.context() as patch:
        patch.setattr(MockDownloader, "download", Mock(side_effect=RuntimeError("download down")))
        res = CliRunner().invoke(app, cli_args + ["--llm"])
    assert res.exit_code == 0, res.output
    assert generate.call_count == 3  # two answers for Acme, one for Volta, none for NOT_FOUND
    assert all(call.kwargs["model"] == "test-model" for call in generate.call_args_list)
    assert "previous answer was invalid" in generate.call_args_list[1].kwargs["contents"]
    assert len(list((tmp_path / "data" / "cache" / "llm").glob("*.json"))) == 3

    before = _saved_jobs(tmp_path)
    assert [j.status for j in before] == [JobStatus.FAILED, JobStatus.FAILED, JobStatus.NOT_FOUND]
    assert before[0].last_good_status is JobStatus.SEARCHED
    assert before[0].data["ranked_by"] == "llm"
    assert before[0].data["search_llm_tokens"] == 20
    assert before[0].data["candidates"][0]["reason"] == "fake Gemini ranking"

    res = CliRunner().invoke(app, cli_args + ["--no-llm"])
    assert res.exit_code == 0, res.output
    after = _saved_jobs(tmp_path)
    assert [j.status for j in after] == [
        JobStatus.DOWNLOADED,
        JobStatus.DOWNLOADED,
        JobStatus.NOT_FOUND,
    ]
    for key in ("ranked_by", "search_llm_tokens", "candidates"):
        assert after[0].data[key] == before[0].data[key]

    calls = generate.call_count
    res = CliRunner().invoke(app, cli_args + ["--llm"])
    assert res.exit_code == 0, res.output
    assert generate.call_count == calls
    assert _saved_jobs(tmp_path) == after  # Job states and persisted ranking/token metadata.


def test_cli_gemini_failure_isolation_and_fallback(cli_args, tmp_path, fake_gemini):
    error = RuntimeError("provider call failed")
    error.code = 400
    generate = fake_gemini(error, "bad JSON", "bad JSON", "bad JSON")
    res = CliRunner().invoke(app, cli_args + ["--llm"])
    assert res.exit_code == 0, res.output
    failed, downloaded, not_found = _saved_jobs(tmp_path)
    assert failed.status is JobStatus.FAILED and failed.last_good_status is JobStatus.PENDING
    assert "LLMCallError" in failed.last_error
    assert downloaded.status is JobStatus.DOWNLOADED
    assert downloaded.data["ranked_by"] == "heuristic"
    assert downloaded.data["search_llm_tokens"] == 30
    assert not_found.status is JobStatus.NOT_FOUND
    assert generate.call_count == 4
