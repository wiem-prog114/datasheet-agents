"""Offline full-chain tests: fake search/downloader/PDF reader/LLM, no network."""

from __future__ import annotations

import csv
import hashlib
import json
import re
from pathlib import Path
from unittest.mock import Mock

from openpyxl import load_workbook
from typer.testing import CliRunner

from adapters.excel_exporter import ExcelExporter
from adapters.gemini_llm import GeminiLLMProvider
from adapters.sqlite_job_store import SQLiteJobStore
from agents.cleaning import CleaningAgent
from agents.download import DownloadAgent
from agents.search import SearchAgent
from domain import (
    DatasheetCandidate,
    DownloadResult,
    JobStatus,
    LLMResponse,
    ModelRecord,
    PageContent,
)
from orchestrator.cli import app
from orchestrator.pipeline import (
    RESULTS_COLUMNS,
    SUMMARY_COLUMNS,
    AcquisitionPipeline,
    result_rows,
    summary_rows,
)
from orchestrator.understanding import build_understanding

PDF = b"%PDF-1.4\n% fake datasheet\n%%EOF\n"


def _query(manufacturer: str, model: str) -> str:
    return f'{manufacturer} "{model}" datasheet pdf'


class FakeSearch:
    def __init__(self, urls_by_query: dict[str, list[str]]) -> None:
        self.urls_by_query = urls_by_query
        self.queries: list[str] = []

    def search(self, query: str, *, max_results: int = 10) -> list[DatasheetCandidate]:
        self.queries.append(query)
        return [
            DatasheetCandidate(url=url, title=url, domain="example.com")
            for url in self.urls_by_query.get(query, [])[:max_results]
        ]


class FakeDownloader:
    def __init__(self, payloads: dict[str, bytes]) -> None:
        self.payloads = payloads
        self.calls: list[str] = []

    def download(self, url: str, dest: Path) -> DownloadResult:
        self.calls.append(url)
        payload = self.payloads.get(url)
        if payload is None:
            return DownloadResult(url=url, ok=False, error="HTTP 404: not found")
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(payload)
        return DownloadResult(
            url=url,
            ok=True,
            file_path=str(dest),
            sha256=hashlib.sha256(payload).hexdigest(),
            size_bytes=len(payload),
            content_type="application/pdf",
        )


class FakePDFReader:
    def __init__(self, pages_by_filename: dict[str, list[PageContent]]) -> None:
        self.pages_by_filename = pages_by_filename
        self.read_files: list[str] = []

    def page_count(self, path: Path) -> int:
        return len(self.pages_by_filename.get(Path(path).name, []))

    def read_pages(self, path: Path) -> list[PageContent]:
        name = Path(path).name
        self.read_files.append(name)
        return self.pages_by_filename[name]


class FakeLLM:
    def __init__(self, replies: dict[str, str | BaseException]) -> None:
        self.replies = dict(replies)
        self.prompts: list[str] = []

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        json_schema: dict | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        self.prompts.append(prompt)
        target = re.search(r"- Model: (.+)", prompt)
        assert target is not None, "prompt has no target model"
        reply = self.replies[target.group(1).strip()]
        if isinstance(reply, BaseException):
            raise reply
        return LLMResponse(text=reply, model="fake-llm", tokens_in=11, tokens_out=7)


def _page(model: str, power: int) -> list[PageContent]:
    return [
        PageContent(
            page=1,
            text=f"{model}\nRated AC power: {power} W",
        )
    ]


def _family_page() -> list[PageContent]:
    return [
        PageContent(
            page=1,
            text=(
                "Volta VT Series\nVT-3000\nRated AC power: 3000 W\nVT-4000\nRated AC power: 4000 W"
            ),
        )
    ]


def _reply(power: int) -> str:
    return json.dumps(
        {
            "values": [
                {
                    "field": "rated_ac_power",
                    "value": power,
                    "unit": "W",
                    "page": 1,
                    "snippet": f"Rated AC power: {power} W",
                    "confidence": 0.95,
                }
            ]
        }
    )


def _record(row: int, manufacturer: str, model: str, power: str) -> ModelRecord:
    return ModelRecord(
        row_number=row,
        manufacturer=manufacturer,
        model=model,
        ac_power_raw=power,
    )


def _pipeline(
    store: SQLiteJobStore,
    search: FakeSearch,
    downloader: FakeDownloader,
    reader: FakePDFReader,
    llm: FakeLLM,
    tmp_path: Path,
) -> AcquisitionPipeline:
    understanding = build_understanding(llm, profile="pv_inverter", pdf_reader=reader)
    return AcquisitionPipeline(
        store,
        CleaningAgent(),
        SearchAgent(search),
        DownloadAgent(downloader, tmp_path / "pdfs"),
        extractor=understanding.extractor,
        validator=understanding.validator,
        max_attempts=3,
    )


def _jobs(store: SQLiteJobStore) -> dict[str, object]:
    return {job.model_id: job for job in store.list_jobs()}


def test_full_chain_success_and_outputs(tmp_path: Path):
    search = FakeSearch(
        {
            _query("Acme", "SunMax 5000"): ["https://acme.example/SunMax-5000.pdf"],
            _query("Volta", "VT-3000"): ["https://volta.example/VT-3000.pdf"],
        }
    )
    downloader = FakeDownloader(
        {
            "https://acme.example/SunMax-5000.pdf": PDF,
            "https://volta.example/VT-3000.pdf": PDF + b"volta",
        }
    )
    reader = FakePDFReader(
        {
            "Acme_SunMax-5000.pdf": _page("Acme SunMax 5000", 5000),
            "Volta_VT-3000.pdf": _page("Volta VT-3000", 3000),
        }
    )
    llm = FakeLLM({"SunMax 5000": _reply(5000), "VT-3000": _reply(3000)})
    store = SQLiteJobStore(tmp_path / "jobs.sqlite")
    try:
        pipeline = _pipeline(store, search, downloader, reader, llm, tmp_path)
        pipeline.ingest(
            [
                _record(1, "Acme", "SunMax 5000", "5 kW"),
                _record(2, "Volta", "VT-3000", "3000 W"),
            ]
        )
        pipeline.run()
        jobs = store.list_jobs()
    finally:
        store.close()

    assert [job.status for job in jobs] == [JobStatus.VALIDATED, JobStatus.VALIDATED]
    for job in jobs:
        assert job.data["extraction"]["model_id"] == job.model_id
        assert job.data["extraction"]["tokens_in"] == 11
        assert job.data["extraction_latency_s"] >= 0
        assert job.data["validation"]["values"]["rated_ac_power"]["verified"] is True
        assert job.data["validation"]["field_status"]["rated_ac_power"] == "OK"

    rows = result_rows(jobs)
    power_rows = {
        (row["model_id"], row["value"], row["status"])
        for row in rows
        if row["field"] == "rated_ac_power"
    }
    assert power_rows == {
        ("acme__sunmax-5000", 5000, "OK"),
        ("volta__vt-3000", 3000, "OK"),
    }

    csv_rows = rows  # same long-format rows feed both exporters
    excel = ExcelExporter().export(
        csv_rows,
        tmp_path / "results.xlsx",
        columns=RESULTS_COLUMNS,
        summary_rows=summary_rows(jobs),
        summary_columns=SUMMARY_COLUMNS,
    )
    workbook = load_workbook(excel)
    assert workbook.sheetnames == ["results", "summary"]
    results_sheet = workbook["results"]
    assert [cell.value for cell in results_sheet[1]] == list(RESULTS_COLUMNS)
    summary_sheet = workbook["summary"]
    metrics = {row[0].value: row[1].value for row in summary_sheet.iter_rows(min_row=2)}
    assert metrics["total_models"] == 2
    assert metrics["status.VALIDATED"] == 2


def test_one_model_failure_is_isolated(tmp_path: Path):
    search = FakeSearch(
        {
            _query("Acme", "SunMax 5000"): ["https://acme.example/SunMax-5000.pdf"],
            _query("Volta", "VT-3000"): ["https://volta.example/VT-3000.pdf"],
        }
    )
    downloader = FakeDownloader(
        {
            "https://acme.example/SunMax-5000.pdf": PDF,
            "https://volta.example/VT-3000.pdf": PDF + b"volta",
        }
    )
    reader = FakePDFReader(
        {
            "Acme_SunMax-5000.pdf": _page("Acme SunMax 5000", 5000),
            "Volta_VT-3000.pdf": _page("Volta VT-3000", 3000),
        }
    )
    llm = FakeLLM(
        {
            "SunMax 5000": _reply(5000),
            "VT-3000": RuntimeError("llm down"),
        }
    )
    store = SQLiteJobStore(tmp_path / "jobs.sqlite")
    try:
        pipeline = _pipeline(store, search, downloader, reader, llm, tmp_path)
        pipeline.ingest(
            [
                _record(1, "Acme", "SunMax 5000", "5 kW"),
                _record(2, "Volta", "VT-3000", "3000 W"),
            ]
        )
        pipeline.run()
        jobs = _jobs(store)
    finally:
        store.close()

    assert jobs["acme__sunmax-5000"].status is JobStatus.VALIDATED
    failed = jobs["volta__vt-3000"]
    assert failed.status is JobStatus.FAILED
    assert failed.last_good_status is JobStatus.DOWNLOADED
    assert failed.attempts == 1
    assert "extraction: RuntimeError: llm down" in failed.last_error


def test_resume_after_failure_skips_finished_steps(tmp_path: Path):
    search = FakeSearch(
        {
            _query("Acme", "SunMax 5000"): ["https://acme.example/SunMax-5000.pdf"],
            _query("Volta", "VT-3000"): ["https://volta.example/VT-3000.pdf"],
        }
    )
    downloader = FakeDownloader(
        {
            "https://acme.example/SunMax-5000.pdf": PDF,
            "https://volta.example/VT-3000.pdf": PDF + b"volta",
        }
    )
    reader = FakePDFReader(
        {
            "Acme_SunMax-5000.pdf": _page("Acme SunMax 5000", 5000),
            "Volta_VT-3000.pdf": _page("Volta VT-3000", 3000),
        }
    )
    llm = FakeLLM(
        {
            "SunMax 5000": _reply(5000),
            "VT-3000": RuntimeError("temporary outage"),
        }
    )
    store = SQLiteJobStore(tmp_path / "jobs.sqlite")
    try:
        pipeline = _pipeline(store, search, downloader, reader, llm, tmp_path)
        pipeline.ingest(
            [
                _record(1, "Acme", "SunMax 5000", "5 kW"),
                _record(2, "Volta", "VT-3000", "3000 W"),
            ]
        )
        pipeline.run()
        assert _jobs(store)["volta__vt-3000"].status is JobStatus.FAILED
        search_calls, download_calls = len(search.queries), len(downloader.calls)

        llm.replies["VT-3000"] = _reply(3000)
        resumed = _pipeline(store, search, downloader, reader, llm, tmp_path)
        resumed.run()
        jobs = _jobs(store)
    finally:
        store.close()

    assert all(job.status is JobStatus.VALIDATED for job in jobs.values())
    assert len(search.queries) == search_calls  # resumes at DOWNLOADED, not PENDING
    assert len(downloader.calls) == download_calls
    assert jobs["volta__vt-3000"].data["validation"]["values"]["rated_ac_power"]["value"] == 3000


def test_family_datasheet_is_shared_but_extracted_per_model(tmp_path: Path):
    shared_url = "https://volta.example/VT-series.pdf"
    search = FakeSearch(
        {
            _query("Volta", "VT-3000"): [shared_url],
            _query("Volta", "VT-4000"): [shared_url],
        }
    )
    downloader = FakeDownloader({shared_url: PDF})
    reader = FakePDFReader({"Volta_VT-3000.pdf": _family_page()})
    llm = FakeLLM({"VT-3000": _reply(3000), "VT-4000": _reply(4000)})
    store = SQLiteJobStore(tmp_path / "jobs.sqlite")
    try:
        pipeline = _pipeline(store, search, downloader, reader, llm, tmp_path)
        pipeline.ingest(
            [
                _record(1, "Volta", "VT-3000", "3000 W"),
                _record(2, "Volta", "VT-4000", "4000 W"),
            ]
        )
        pipeline.run()
        jobs = _jobs(store)
    finally:
        store.close()

    assert all(job.status is JobStatus.VALIDATED for job in jobs.values())
    first = jobs["volta__vt-3000"]
    second = jobs["volta__vt-4000"]
    assert second.data["duplicate_of"] == first.data["pdf_path"]
    assert second.data["pdf_path"] == first.data["pdf_path"]
    assert not (tmp_path / "pdfs" / "Volta_VT-4000.pdf").exists()
    assert jobs["volta__vt-3000"].data["extraction"]["model_id"] == "volta__vt-3000"
    assert jobs["volta__vt-4000"].data["extraction"]["model_id"] == "volta__vt-4000"
    assert "Model: VT-3000" in "\n".join(llm.prompts)
    assert "Model: VT-4000" in "\n".join(llm.prompts)
    assert jobs["volta__vt-3000"].data["validation"]["values"]["rated_ac_power"]["value"] == 3000
    assert jobs["volta__vt-4000"].data["validation"]["values"]["rated_ac_power"]["value"] == 4000


def test_cli_run_full_chain_writes_outputs(tmp_path: Path, samples_dir: Path, monkeypatch):
    monkeypatch.setattr("orchestrator.cli.load_dotenv", lambda **kwargs: None)
    monkeypatch.setenv("SEARCH_PROVIDER", "mock")
    llm = FakeLLM({"SunMax 5000": _reply(5000), "VT-3000": _reply(3000)})
    reader = FakePDFReader(
        {
            "Acme_SunMax-5000.pdf": _page("Acme SunMax 5000", 5000),
            "Volta_VT-3000.pdf": _page("Volta VT-3000", 3000),
        }
    )

    def fake_build_understanding(llm_provider, *, profile: str, **kwargs):
        return build_understanding(llm_provider, profile=profile, pdf_reader=reader)

    monkeypatch.setattr("orchestrator.cli._build_llm", lambda settings: llm)
    monkeypatch.setattr("orchestrator.cli.build_understanding", fake_build_understanding)
    data_dir = tmp_path / "data"

    result = CliRunner().invoke(
        app,
        [
            "run",
            "--input",
            str(samples_dir / "models_sample.csv"),
            "--profile",
            "pv_inverter",
            "--limit",
            "2",
            "--data-dir",
            str(data_dir),
            "--samples-dir",
            str(samples_dir),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "results CSV" in result.output and "results Excel" in result.output

    store = SQLiteJobStore(data_dir / "jobs.sqlite")
    try:
        jobs = store.list_jobs()
    finally:
        store.close()
    assert [job.status for job in jobs] == [JobStatus.VALIDATED, JobStatus.VALIDATED]

    with (data_dir / "results.csv").open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter=";"))
    assert [row["field"] for row in rows[:1]] == ["rated_ac_power"]
    powers = {
        (row["model_id"], row["value"], row["status"])
        for row in rows
        if row["field"] == "rated_ac_power"
    }
    assert powers == {
        ("acme__sunmax-5000", "5000", "OK"),
        ("volta__vt-3000", "3000", "OK"),
    }
    assert (data_dir / "results.xlsx").is_file()


def test_cli_run_no_llm_skips_extraction(tmp_path: Path, samples_dir: Path, monkeypatch):
    monkeypatch.setattr("orchestrator.cli.load_dotenv", lambda **kwargs: None)
    monkeypatch.setattr(
        GeminiLLMProvider,
        "from_settings",
        Mock(side_effect=AssertionError("LLM must not be built with --no-llm")),
    )
    monkeypatch.setenv("SEARCH_PROVIDER", "mock")
    data_dir = tmp_path / "data"

    result = CliRunner().invoke(
        app,
        [
            "run",
            "--input",
            str(samples_dir / "models_sample.csv"),
            "--profile",
            "pv_inverter",
            "--limit",
            "2",
            "--data-dir",
            str(data_dir),
            "--samples-dir",
            str(samples_dir),
            "--no-llm",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "acquisition only" in result.output.lower()

    store = SQLiteJobStore(data_dir / "jobs.sqlite")
    try:
        jobs = store.list_jobs()
    finally:
        store.close()
    assert [job.status for job in jobs] == [JobStatus.DOWNLOADED, JobStatus.DOWNLOADED]
    assert (data_dir / "acquisition.csv").is_file()
    assert not (data_dir / "results.csv").exists()
    assert not (data_dir / "results.xlsx").exists()
