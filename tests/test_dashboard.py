"""Offline tests for the read-only batch dashboard in ui/dashboard.py."""

from __future__ import annotations

from pathlib import Path

import pymupdf

from adapters.sqlite_job_store import SQLiteJobStore
from agents.sources import SourceRules
from domain.jobs import JobStatus
from domain.models import JobState
from ui.dashboard import (
    build_model_rows,
    build_overview,
    build_proof_rows,
    display_value,
    find_batch_folders,
    load_jobs,
    render_page_png,
    resolve_pdf_path,
)

SNIPPET = "Rated AC output power: 5000 W"


def _make_pdf(path: Path, text: str) -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    doc.save(path)
    doc.close()


def _validated_data(model_id: str, pdf_path: Path) -> dict[str, object]:
    """``JobState.data`` shaped exactly like the one written by the pipeline."""
    value = {
        "field": "rated_ac_power",
        "value": 5000,
        "unit": "W",
        "source_file": str(pdf_path),
        "page": 1,
        "snippet": SNIPPET,
        "confidence": 1.0,
        "verified": True,
    }
    return {
        "datasheet_url": "https://www.st.com/resource/datasheet.pdf",
        "pdf_path": str(pdf_path),
        "extraction": {
            "model_id": model_id,
            "source_file": str(pdf_path),
            "values": {"rated_ac_power": value},
            "tokens_in": 100,
            "tokens_out": 40,
            "latency_s": 1.5,
        },
        "extraction_tokens_in": 100,
        "extraction_tokens_out": 40,
        "search_llm_tokens": 10,
        "search_latency_s": 0.5,
        "download_latency_s": 1.0,
        "extraction_latency_s": 1.5,
        "validation_latency_s": 0.25,
        "validation": {
            "values": {"rated_ac_power": value},
            "issues": [
                {
                    "model_id": model_id,
                    "field": "rated_ac_power",
                    "severity": "WARNING",
                    "reason": "quoted row has different values across columns",
                    "value": 5000,
                }
            ],
            "field_status": {"rated_ac_power": "WARNING"},
            "latency_s": 0.25,
            "error_count": 0,
            "warning_count": 1,
        },
    }


def _seed_batch(folder: Path) -> tuple[Path, Path]:
    """Create a folder with a store holding one VALIDATED and one FAILED job."""
    folder.mkdir(parents=True)
    pdf_path = folder / "pdfs" / "ST_STM32.pdf"
    pdf_path.parent.mkdir()
    _make_pdf(pdf_path, SNIPPET)

    store = SQLiteJobStore(folder / "jobs.sqlite")
    try:
        store.create_job(
            JobState(
                model_id="stmicroelectronics__stm32",
                manufacturer="STMicroelectronics",
                model="STM32",
                status=JobStatus.VALIDATED,
                last_good_status=JobStatus.VALIDATED,
                data=_validated_data("stmicroelectronics__stm32", pdf_path),
            )
        )
        store.create_job(
            JobState(
                model_id="acme__sun5000",
                manufacturer="Acme",
                model="Sun-5000",
                status=JobStatus.FAILED,
                last_good_status=JobStatus.SEARCHED,
                attempts=2,
                last_error="download: HTTP 404 for every candidate",
                data={
                    "datasheet_url": "https://www.octopart.com/part/sun-5000",
                    "pdf_path": "",
                    "download_errors": ["HTTP 404"],
                },
            )
        )
    finally:
        store.close()
    return folder, pdf_path


def test_find_batch_folders_ignores_folders_without_a_store(tmp_path: Path) -> None:
    assert find_batch_folders(tmp_path / "missing") == []
    assert find_batch_folders(tmp_path) == []

    (tmp_path / "no_store").mkdir()
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "deep").mkdir()

    folder, _ = _seed_batch(tmp_path / "batch")
    assert find_batch_folders(tmp_path) == [folder]


def test_load_jobs_and_overview(tmp_path: Path) -> None:
    folder, _ = _seed_batch(tmp_path / "batch")
    jobs = load_jobs(folder / "jobs.sqlite")
    assert {job.model_id for job in jobs} == {"stmicroelectronics__stm32", "acme__sun5000"}

    overview = build_overview(jobs)
    assert overview.total_models == 2
    assert overview.validated == 1
    assert overview.validated_pct == 50.0
    assert overview.failed == 1
    assert overview.not_found == 0
    assert overview.warning_count == 1
    assert overview.error_count == 0
    assert overview.total_tokens == 150
    assert overview.total_time_s == 3.25
    assert overview.status_counts["VALIDATED"] == 1
    assert overview.status_counts["PENDING"] == 0
    assert overview.step_counts == {"search": 1, "download": 1, "extraction": 1, "validation": 1}
    assert overview.step_means["search"] == 0.5

    empty = build_overview([])
    assert (empty.total_models, empty.validated_pct, empty.total_tokens) == (0, 0.0, 0)


def test_model_rows_badges_and_failure_reason(tmp_path: Path) -> None:
    folder, _ = _seed_batch(tmp_path / "batch")
    jobs = load_jobs(folder / "jobs.sqlite")
    rules = SourceRules(
        official_domains={"stmicroelectronics": ("st.com",)},
        aggregator_domains=("octopart.com",),
    )
    rows = {row.model_id: row for row in build_model_rows(jobs, rules, folder=folder)}

    official = rows["stmicroelectronics__stm32"]
    assert official.host == "www.st.com"
    assert official.source_kind == "official"
    assert official.status == "VALIDATED"
    assert official.pdf_exists is True
    assert official.failure_reason == ""

    aggregator = rows["acme__sun5000"]
    assert aggregator.host == "www.octopart.com"
    assert aggregator.source_kind == "aggregator"
    assert aggregator.attempts == 2
    assert aggregator.pdf_path == ""
    assert "HTTP 404" in aggregator.failure_reason

    # Without rules (missing/invalid sources.yaml) badges degrade to "unknown".
    unlabelled = build_model_rows(jobs, None, folder=folder)
    assert {row.source_kind for row in unlabelled} == {"unknown"}


def test_proof_rows_match_the_pipeline_layout(tmp_path: Path) -> None:
    folder, _ = _seed_batch(tmp_path / "batch")
    jobs = {job.model_id: job for job in load_jobs(folder / "jobs.sqlite")}
    rows = build_proof_rows(jobs["stmicroelectronics__stm32"])
    assert len(rows) == 1
    row = rows[0]
    assert (row["field"], row["value"], row["unit"], row["page"]) == (
        "rated_ac_power",
        5000,
        "W",
        1,
    )
    assert row["snippet"] == SNIPPET
    assert row["status"] == "WARNING"
    assert "different values" in str(row["reason"])
    assert display_value(row["value"]) == "5000"
    assert display_value(None) == "NA"
    assert display_value("NA") == "NA"

    assert build_proof_rows(jobs["acme__sun5000"]) == []


def test_render_page_with_highlight_and_missing_inputs(tmp_path: Path) -> None:
    pdf_path = tmp_path / "datasheet.pdf"
    _make_pdf(pdf_path, SNIPPET)

    png, hits = render_page_png(pdf_path, 1, SNIPPET)
    assert png is not None and png.startswith(b"\x89PNG")
    assert hits >= 1

    png_plain, no_hits = render_page_png(pdf_path, 1, "text that is not in the PDF")
    assert png_plain is not None
    assert no_hits == 0

    png_no_quote, hits_no_quote = render_page_png(pdf_path, 1, None)
    assert png_no_quote is not None
    assert hits_no_quote == 0

    # Long snippets are collapsed to single spaces before the second search pass.
    png_wrapped, wrapped_hits = render_page_png(pdf_path, 1, "Rated AC output\npower: 5000 W")
    assert png_wrapped is not None
    assert wrapped_hits >= 1

    assert render_page_png(tmp_path / "missing.pdf", 1, SNIPPET) == (None, 0)
    assert render_page_png(pdf_path, 99, SNIPPET) == (None, 0)


def test_resolve_pdf_path(tmp_path: Path) -> None:
    assert resolve_pdf_path(None, tmp_path) is None
    absolute = tmp_path / "absolute.pdf"
    _make_pdf(absolute, SNIPPET)
    assert resolve_pdf_path(str(absolute), tmp_path) == absolute

    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    stored = pdfs / "relative.pdf"
    _make_pdf(stored, SNIPPET)
    assert resolve_pdf_path("pdfs/relative.pdf", tmp_path) == stored
    assert resolve_pdf_path("relative.pdf", tmp_path) == stored

    best_guess = resolve_pdf_path("pdfs/not_there.pdf", tmp_path)
    assert best_guess is not None
    assert not best_guess.is_file()


def test_app_shows_messages_instead_of_a_traceback(monkeypatch, tmp_path: Path) -> None:
    from streamlit.testing.v1 import AppTest

    app = Path(__file__).resolve().parents[1] / "ui" / "dashboard.py"

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "missing"))
    app_test = AppTest.from_file(str(app), default_timeout=60).run()
    assert not app_test.exception
    assert any("not found" in info.value for info in app_test.info)

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    app_test = AppTest.from_file(str(app), default_timeout=60).run()
    assert not app_test.exception
    assert any("jobs.sqlite" in info.value for info in app_test.info)


def test_app_renders_a_seeded_batch(monkeypatch, tmp_path: Path) -> None:
    from streamlit.testing.v1 import AppTest

    _seed_batch(tmp_path / "batch")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    app = Path(__file__).resolve().parents[1] / "ui" / "dashboard.py"

    app_test = AppTest.from_file(str(app), default_timeout=120).run()
    assert not app_test.exception
    assert app_test.title[0].value == "Batch dashboard"
    metrics = {metric.label: metric.value for metric in app_test.metric}
    assert metrics["Models"] == "2"
    assert metrics["Validated"] == "50%"
    assert metrics["FAILED"] == "1"
    assert metrics["Total tokens"] == "150"
