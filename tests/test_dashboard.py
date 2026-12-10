"""Offline tests for the read-only batch dashboard in ui/dashboard.py."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

import pymupdf
import pytest

from adapters.sqlite_job_store import SQLiteJobStore
from agents.sources import SourceRules
from domain.jobs import JobStatus
from domain.models import JobState
from ui.dashboard import (
    EVAL_MISMATCHES_FILE,
    EVAL_MODELS_FILE,
    EVAL_SUMMARY_FILE,
    build_model_rows,
    build_overview,
    build_proof_rows,
    build_quality,
    compare_eval_fields,
    compare_runs,
    display_value,
    filter_model_rows,
    find_batch_folders,
    find_eval_folders,
    format_pct,
    load_evaluation,
    load_jobs,
    load_manual_models,
    render_page_png,
    resolve_pdf_path,
    status_options,
    tr,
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
    assert any("introuvable" in info.value for info in app_test.info)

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
    assert app_test.title[0].value == "Tableau de bord des fiches techniques"
    metrics = {metric.label: metric.value for metric in app_test.metric}
    assert metrics["Modèles soumis"] == "2"
    assert metrics["Validés"] == "1 (50.0%)"
    assert metrics["Échec"] == "1"
    assert metrics["Jetons enregistrés"] == "150"
    assert "Couverture globale" in metrics
    assert "Valeurs signalées" in metrics
    assert "Signalements de validation" in metrics
    charts = [json.loads(chart.proto.spec) for chart in app_test.get("vega_lite_chart")]
    status_chart = charts[0]
    # Horizontal bars: statuses on the y axis, only statuses that occur, with labels.
    assert status_chart["encoding"]["x"]["title"] == "Modèles"
    assert status_chart["encoding"]["y"]["field"] == "label"
    assert status_chart["layer"][0]["encoding"]["color"]["scale"]["range"] == [
        "#047857",
        "#b91c1c",
    ]
    assert status_chart["layer"][1]["mark"]["type"] == "text"
    app_test.selectbox(key="proof_model").set_value("stmicroelectronics__stm32").run()
    assert not app_test.exception
    assert len(app_test.get("image")) == 1  # cited PDF page remains visible
    assert any("6 stations : nettoyage" in caption.value for caption in app_test.caption)


# --------------------------------------------------------------- quality helpers

SUMMARY_COLUMNS = (
    "field",
    "support",
    "expected_non_na",
    "expected_na",
    "tp",
    "wrong_values",
    "fn",
    "fp",
    "tn",
    "precision",
    "recall",
    "na_correctness",
    "page_checked",
    "page_matches",
    "page_accuracy",
    "ocr_warnings",
    "ocr_notes",
    "pages_sent",
    "page_selection_note",
    "warnings",
)

MODEL_COLUMNS = (
    "model_id",
    "manufacturer",
    "model",
    "pdf_file",
    "status",
    "error",
    "llm_model",
    "cached",
    "real_tokens_in",
    "real_tokens_out",
    "real_latency_s",
    "warnings",
    "wrong_values",
    "page_checked",
    "page_matches",
    "page_accuracy",
    "ocr_warnings",
    "ocr_notes",
    "pages_sent",
    "page_selection_note",
)

MISMATCH_COLUMNS = (
    "model_id",
    "field",
    "expected",
    "expected_unit",
    "predicted",
    "predicted_unit",
    "expected_page",
    "predicted_page",
)


def _summary_row(
    field: str,
    *,
    tp: int = 1,
    wrong: int = 0,
    fn: int = 0,
    fp: int = 0,
    tn: int = 0,
    page_checked: int = 2,
    page_matches: int = 1,
    precision: str = "",
    recall: str = "",
    na_correctness: str = "",
    page: str = "",
    warnings: int = 0,
) -> dict[str, object]:
    return {
        "field": field,
        "support": tp + wrong + fn + fp + tn,
        "tp": tp,
        "wrong_values": wrong,
        "fn": fn,
        "fp": fp,
        "tn": tn,
        "precision": precision,
        "recall": recall,
        "na_correctness": na_correctness,
        "page_checked": page_checked,
        "page_matches": page_matches,
        "page_accuracy": page,
        "warnings": warnings,
    }


def _write_eval_folder(
    folder: Path,
    *,
    summary: list[dict[str, object]],
    models: list[dict[str, object]] | None = None,
    mismatches: list[dict[str, object]] | None = None,
) -> Path:
    """A small but complete evaluation folder, shaped like ``eval.runner`` output."""
    folder.mkdir(parents=True)

    def write(name: str, columns: tuple[str, ...], rows: list[dict[str, object]]) -> None:
        with (folder / name).open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=list(columns),
                delimiter=";",
                restval="",
                extrasaction="ignore",
            )
            writer.writeheader()
            writer.writerows(rows)

    write(EVAL_SUMMARY_FILE, SUMMARY_COLUMNS, summary)
    write(EVAL_MODELS_FILE, MODEL_COLUMNS, models or [])
    write(EVAL_MISMATCHES_FILE, MISMATCH_COLUMNS, mismatches or [])
    return folder


def _bare_job(model_id: str, status: JobStatus = JobStatus.PENDING) -> JobState:
    return JobState(
        model_id=model_id,
        manufacturer="Acme",
        model=model_id.split("__")[-1].upper(),
        status=status,
        last_good_status=status,
    )


def _stored_value(field: str, value: object) -> dict[str, object]:
    if value == "NA":
        return {"field": field, "value": "NA"}
    return {
        "field": field,
        "value": value,
        "unit": None,
        "source_file": "datasheet.pdf",
        "page": 1,
        "snippet": "proof",
        "confidence": 1.0,
        "verified": True,
    }


def _validation_job(
    model_id: str,
    values: dict[str, dict[str, object]],
    issues: list[dict[str, object]] | None = None,
) -> JobState:
    issue_list = list(issues or [])
    return JobState(
        model_id=model_id,
        manufacturer="Acme",
        model=model_id.split("__")[-1].upper(),
        status=JobStatus.VALIDATED,
        last_good_status=JobStatus.VALIDATED,
        data={
            "validation": {
                "values": values,
                "issues": issue_list,
                "field_status": {},
                "warning_count": len(issue_list),
                "error_count": 0,
            }
        },
    )


def _warning(model_id: str, field: str, reason: str) -> dict[str, object]:
    return {
        "model_id": model_id,
        "field": field,
        "severity": "WARNING",
        "reason": reason,
        "value": 1,
    }


def test_quality_coverage_uses_validated_models_only() -> None:
    jobs = [
        _validation_job(
            "acme__one",
            {"power": _stored_value("power", 5000), "ip": _stored_value("ip", "NA")},
            [_warning("acme__one", "power", "quoted row has different values")],
        ),
        _validation_job(
            "acme__two",
            {"power": _stored_value("power", "NA"), "ip": _stored_value("ip", "NA")},
            [
                _warning("acme__two", "power", "quoted row has different values"),
                _warning("acme__two", "ip", "family phrasing"),
            ],
        ),
        _bare_job("acme__failed", JobStatus.FAILED),
    ]

    quality = build_quality(jobs)
    assert quality.total_models == 3
    assert quality.validated_models == 2  # the FAILED model is not a denominator
    coverage = {item.field: item for item in quality.coverage}
    assert coverage["power"].non_na == 1
    assert coverage["power"].coverage == 0.5
    assert coverage["ip"].non_na == 0
    assert quality.na_everywhere == ("ip",)
    assert quality.warning_total == 3
    assert quality.warnings_by_reason == (
        ("quoted row has different values", 2),
        ("family phrasing", 1),
    )
    assert quality.warnings_by_model == (("acme__two", 2), ("acme__one", 1))

    empty = build_quality([_bare_job("acme__pending")])
    assert empty.validated_models == 0
    assert empty.coverage == ()
    assert empty.warning_total == 0


def test_eval_folder_discovery_loading_and_comparison(tmp_path: Path) -> None:
    first = _write_eval_folder(
        tmp_path / "eval_a",
        summary=[
            _summary_row("architecture", precision="0.5", recall="1.0", page="0.5"),
            _summary_row("OVERALL", precision="0.5", recall="1.0", page="0.5"),
        ],
        models=[
            {
                "model_id": "acme__one",
                "status": "OK",
                "pdf_file": "acme.pdf",
                "warnings": 2,
                "ocr_notes": "page 9 has no text layer",
                "pages_sent": "1, 2 (2/9)",
                "page_selection_note": "pages 7-8 skipped",
            }
        ],
        mismatches=[
            {
                "model_id": "acme__one",
                "field": "architecture",
                "expected": "RISC",
                "predicted": "CISC",
                "expected_page": "3",
                "predicted_page": "1",
            }
        ],
    )
    second = _write_eval_folder(
        tmp_path / "eval_b",
        summary=[
            _summary_row("architecture", precision="0.75", recall="0.5", page="1.0"),
            _summary_row("OVERALL", precision="0.75", recall="0.5", page="1.0"),
        ],
    )

    assert find_eval_folders(tmp_path) == [first, second]
    assert find_eval_folders(tmp_path / "missing") == []

    data = load_evaluation(first)
    assert [item.field for item in data.fields] == ["architecture", "OVERALL"]
    assert data.overall.precision == 0.5
    assert data.overall.page_accuracy == 0.5
    assert data.models[0].ocr_notes == "page 9 has no text layer"
    assert data.models[0].page_selection_note == "pages 7-8 skipped"
    assert data.mismatches[0].expected == "RISC"
    assert data.mismatches[0].predicted_page == "1"
    assert format_pct(data.overall.recall) == "100.0%"
    assert format_pct(None) == "N/A"

    deltas = compare_eval_fields(data, load_evaluation(second))
    architecture = next(row for row in deltas if row["field"] == "architecture")
    assert architecture["precision_a"] == 0.5
    assert architecture["precision_b"] == 0.75
    assert architecture["precision_delta"] == pytest.approx(0.25)
    assert architecture["recall_delta"] == pytest.approx(-0.5)
    assert deltas[-1]["field"] == "OVERALL"  # overall stays last

    with pytest.raises(ValueError, match=EVAL_SUMMARY_FILE):
        load_evaluation(tmp_path / "missing")

    (tmp_path / "empty_eval").mkdir()
    (tmp_path / "empty_eval" / EVAL_SUMMARY_FILE).write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        load_evaluation(tmp_path / "empty_eval")


def test_manual_models_file_and_models_status_filter(tmp_path: Path) -> None:
    path = tmp_path / "manual_models.txt"
    assert load_manual_models(path) is None  # absent -> the column stays hidden

    path.write_text("", encoding="utf-8")
    assert load_manual_models(path) == set()

    path.write_text("# comment\n\nacme__one  \nacme__two\n", encoding="utf-8")
    assert load_manual_models(path) == {"acme__one", "acme__two"}

    jobs = [
        _bare_job("acme__one", JobStatus.VALIDATED),
        _bare_job("acme__two", JobStatus.FAILED),
    ]
    rows = build_model_rows(jobs, None, manual_ids={"acme__one"})
    assert {row.model_id: row.supplied_manually for row in rows} == {
        "acme__one": True,
        "acme__two": False,
    }
    assert all(not row.supplied_manually for row in build_model_rows(jobs, None))

    assert status_options(rows) == ["VALIDATED", "FAILED"]
    assert [row.model_id for row in filter_model_rows(rows, "All")] == [
        "acme__one",
        "acme__two",
    ]
    assert [row.model_id for row in filter_model_rows(rows, "FAILED")] == ["acme__two"]
    assert filter_model_rows(rows, "DOWNLOADED") == []


def test_compare_runs_reports_status_differences() -> None:
    first = [
        _bare_job("acme__one", JobStatus.VALIDATED),
        _bare_job("acme__two", JobStatus.FAILED),
    ]
    second = [
        _bare_job("acme__one", JobStatus.FAILED),
        _bare_job("acme__three", JobStatus.VALIDATED),
    ]
    comparison = compare_runs(first, second)
    assert comparison.first.validated == 1
    assert comparison.first.failed == 1
    assert comparison.second.validated == 1
    assert {
        item["model_id"]: (item["status_a"], item["status_b"])
        for item in comparison.status_differences
    } == {
        "acme__one": ("VALIDATED", "FAILED"),
        "acme__three": ("absent", "VALIDATED"),
        "acme__two": ("FAILED", "absent"),
    }

    same = compare_runs(first, first)
    assert same.status_differences == ()


# ------------------------------------------------------------ AppTest coverage


def test_app_evaluation_tab_reads_a_folder(monkeypatch, tmp_path: Path) -> None:
    from streamlit.testing.v1 import AppTest

    _write_eval_folder(
        tmp_path / "eval_a",
        summary=[
            _summary_row("architecture", precision="0.5", recall="0.5", page="0.5"),
            _summary_row("OVERALL", precision="0.5", recall="0.5", page="0.5"),
        ],
        mismatches=[
            {
                "model_id": "acme__one",
                "field": "architecture",
                "expected": "RISC",
                "predicted": "CISC",
                "expected_page": "3",
                "predicted_page": "1",
            }
        ],
    )
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    app = Path(__file__).resolve().parents[1] / "ui" / "dashboard.py"

    app_test = AppTest.from_file(str(app), default_timeout=120).run()
    assert not app_test.exception
    assert "Dossier d’évaluation" in {box.label for box in app_test.selectbox}
    metrics = {metric.label: metric.value for metric in app_test.metric}
    assert metrics["Précision"] == "50.0%"
    assert metrics["Rappel"] == "50.0%"
    assert metrics["Exactitude des pages"] == "50.0%"


def test_app_compare_tab_with_two_runs_and_two_evaluations(monkeypatch, tmp_path: Path) -> None:
    from streamlit.testing.v1 import AppTest

    _seed_batch(tmp_path / "run_a")
    _seed_batch(tmp_path / "run_b")
    for name, precision in (("eval_a", "0.5"), ("eval_b", "0.6")):
        _write_eval_folder(
            tmp_path / name,
            summary=[
                _summary_row("architecture", precision=precision),
                _summary_row("OVERALL", precision=precision),
            ],
        )
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    app = Path(__file__).resolve().parents[1] / "ui" / "dashboard.py"

    app_test = AppTest.from_file(str(app), default_timeout=120).run()
    assert not app_test.exception
    labels = {box.label for box in app_test.selectbox}
    assert {"Exécution A", "Exécution B", "Évaluation A", "Évaluation B"} <= labels
    assert {"Exécutions du pipeline", "Dossiers d’évaluation"} <= {
        h.value for h in app_test.subheader
    }
    # Tables are escaped HTML (st.dataframe needs pandas in a live server).
    assert len(app_test.dataframe) == 0
    tables = [b.value for b in app_test.markdown if 'class="dash-table"' in b.value]
    assert any("<th>Indicateur</th>" in t for t in tables)  # run comparison
    assert any("Δ Précision" in t for t in tables)  # evaluation comparison


def test_html_table_escapes_and_aligns_numbers() -> None:
    from ui.dashboard import _html_table

    class _Sink:
        def __init__(self) -> None:
            self.body = ""

        def markdown(self, body: str, **_: object) -> None:
            self.body = body

    sink = _Sink()
    _html_table(sink, [{"<a>": "<b>", "n": 3, "f": 0.5}, {"<a>": None, "n": 4}])
    assert "<th>&lt;a&gt;</th>" in sink.body and "<td>&lt;b&gt;</td>" in sink.body
    assert '<td style="text-align:right">3</td>' in sink.body
    assert "<td>—</td>" in sink.body  # missing value


def test_app_models_manual_column_and_status_filter(monkeypatch, tmp_path: Path) -> None:
    from streamlit.testing.v1 import AppTest

    folder, _ = _seed_batch(tmp_path / "batch")
    (folder / "manual_models.txt").write_text("stmicroelectronics__stm32\n", encoding="utf-8")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    app = Path(__file__).resolve().parents[1] / "ui" / "dashboard.py"

    app_test = AppTest.from_file(str(app), default_timeout=120).run()
    assert not app_test.exception
    table = next(block.value for block in app_test.markdown if "<th>Modèle</th>" in block.value)
    assert "fourni manuellement" in table
    assert "www.st.com" not in table  # failed candidate is not the provenance
    assert "agrégateur" in table
    assert "badge-green" in table and "Validé" in table
    assert "badge-red" in table and "Échec" in table
    assert "<th>Tentatives</th>" in table  # one job has two attempts
    assert 'title="' in table and ">ST_STM32.pdf</span>" in table
    assert "Filtrer par statut" in {box.label for box in app_test.selectbox}

    status_box = next(box for box in app_test.selectbox if box.key == "status_filter")
    status_box.set_value("FAILED").run()
    assert not app_test.exception
    assert any("1 modèles affichés sur 2" in caption.value for caption in app_test.caption)

    (folder / "manual_models.txt").write_text("", encoding="utf-8")
    app_test = AppTest.from_file(str(app), default_timeout=120).run()
    assert not app_test.exception
    assert any("est vide" in info.value for info in app_test.info)


def test_app_reports_missing_and_broken_evaluation_folders(monkeypatch, tmp_path: Path) -> None:
    from streamlit.testing.v1 import AppTest

    (tmp_path / "empty_eval").mkdir()
    (tmp_path / "empty_eval" / EVAL_SUMMARY_FILE).write_text("", encoding="utf-8")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    app = Path(__file__).resolve().parents[1] / "ui" / "dashboard.py"

    app_test = AppTest.from_file(str(app), default_timeout=120).run()
    assert not app_test.exception
    assert any("CSV absent, vide" in error.value for error in app_test.error)

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "no_such_folder"))
    app_test = AppTest.from_file(str(app), default_timeout=120).run()
    assert not app_test.exception
    assert any("introuvable" in info.value for info in app_test.info)

    empty_base = tmp_path / "empty_base"
    empty_base.mkdir()
    monkeypatch.setenv("DATA_DIR", str(empty_base))
    app_test = AppTest.from_file(str(app), default_timeout=120).run()
    assert not app_test.exception
    assert any("Aucun dossier d’évaluation" in info.value for info in app_test.info)


def test_app_english_switch_and_back(monkeypatch, tmp_path: Path) -> None:
    from streamlit.testing.v1 import AppTest

    _seed_batch(tmp_path / "batch")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    app = Path(__file__).resolve().parents[1] / "ui" / "dashboard.py"
    app_test = AppTest.from_file(str(app), default_timeout=120).run()
    app_test.selectbox(key="language").set_value("en").run()
    assert not app_test.exception
    assert app_test.title[0].value == "Datasheet batch dashboard"
    assert [tab.label for tab in app_test.tabs] == [
        "Overview",
        "Models",
        "Quality",
        "Proof",
        "Evaluation",
        "Compare",
    ]
    metrics = {metric.label: metric.value for metric in app_test.metric}
    assert metrics["Submitted models"] == "2"
    assert metrics["Validated"] == "1 (50.0%)"
    assert metrics["Failed"] == "1"
    assert "Status filter" in {box.label for box in app_test.selectbox}
    table = next(block.value for block in app_test.markdown if "<th>Model</th>" in block.value)
    assert ">Validated</span>" in table
    assert ">official</span>" in table
    assert any(
        "Coverage = non-NA values / 1 validated models out of 2" in c.value
        for c in app_test.caption
    )
    app_test.run()  # language persists across reruns
    assert app_test.title[0].value == "Datasheet batch dashboard"
    app_test.selectbox(key="language").set_value("fr").run()
    assert not app_test.exception
    assert app_test.title[0].value == "Tableau de bord des fiches techniques"


def test_app_preferred_runs_and_coverage_denominator(monkeypatch, tmp_path: Path) -> None:
    from streamlit.testing.v1 import AppTest

    for name in ("aaa", "baseline_mcu30", "final_mcu30"):
        _seed_batch(tmp_path / name)
    before = {
        path: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in tmp_path.rglob("*")
        if path.is_file()
    }
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    app = Path(__file__).resolve().parents[1] / "ui" / "dashboard.py"
    app_test = AppTest.from_file(str(app), default_timeout=120).run()
    assert not app_test.exception
    assert app_test.selectbox(key="job_store").value.name == "final_mcu30"
    assert app_test.selectbox(key="compare_run_a").value.name == "baseline_mcu30"
    assert app_test.selectbox(key="compare_run_b").value.name == "final_mcu30"
    assert any(
        "Couverture = valeurs non NA / 1 modèles validés sur 2" in c.value for c in app_test.caption
    )
    assert any("périmètre égal" in c.value for c in app_test.caption)
    after = {
        path: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in tmp_path.rglob("*")
        if path.is_file()
    }
    assert after == before  # no store/PDF modifications, no new files


def test_app_wrapped_proof_and_zero_attempts(monkeypatch, tmp_path: Path) -> None:
    from streamlit.testing.v1 import AppTest

    folder = tmp_path / "batch"
    folder.mkdir()
    reason = "Long reason <unsafe> " * 40
    quote = "Long quote & evidence " * 50
    job = _validation_job(
        "acme__one",
        {"power": _stored_value("power", 5000)},
        [_warning("acme__one", "power", reason)],
    )
    job.data["validation"]["values"]["power"]["snippet"] = quote
    job.data["validation"]["field_status"] = {"power": "WARNING"}
    job.data["extraction"] = {
        "model_id": job.model_id,
        "source_file": "datasheet.pdf",
        "values": job.data["validation"]["values"],
    }
    store = SQLiteJobStore(folder / "jobs.sqlite")
    try:
        store.create_job(job)
    finally:
        store.close()
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    app = Path(__file__).resolve().parents[1] / "ui" / "dashboard.py"
    app_test = AppTest.from_file(str(app), default_timeout=120).run()
    assert not app_test.exception
    models = next(b.value for b in app_test.markdown if "<th>Modèle</th>" in b.value)
    assert "Tentatives" not in models
    assert ">autre</span>" in models
    proof = next(b.value for b in app_test.markdown if "<th>Citation (preuve)</th>" in b.value)
    assert reason.replace("<unsafe>", "&lt;unsafe&gt;") in proof
    assert quote.replace("&", "&amp;") in proof
    assert "<unsafe>" not in proof
    assert any(
        # Long text wraps between words, never inside a word.
        "white-space: pre-wrap" in b.value and "word-break: normal" in b.value
        for b in app_test.markdown
    )


def test_translation_dictionary_covers_statuses_and_theme() -> None:
    import tomllib

    for status in JobStatus:
        assert tr(status.value, language="fr") != status.value
        assert tr(status.value, language="en") != status.value
    config = Path(__file__).resolve().parents[1] / ".streamlit" / "config.toml"
    theme = tomllib.loads(config.read_text(encoding="utf-8"))
    assert theme["client"]["toolbarMode"] == "minimal"
    assert theme["theme"]["base"] == "light"


# ------------------------------------------------------- presentation additions


def _job(model_id: str, status: JobStatus, data: dict[str, object]) -> JobState:
    return JobState(
        model_id=model_id,
        manufacturer="M",
        model=model_id,
        status=status,
        last_good_status=status,
        data=data,
    )


def test_overview_counts_values_flags_and_records(tmp_path: Path) -> None:
    data = _validated_data("m__a", tmp_path / "a.pdf")
    validation = data["validation"]
    validation["values"]["other"] = {"field": "other", "value": "NA"}
    # A second issue on the same field: 2 records, still 1 flagged value.
    validation["issues"].append({**validation["issues"][0], "reason": "second"})
    validation["issues"].append({"model_id": "m__a", "field": None, "severity": "WARNING"})
    jobs = [
        _job("m__a", JobStatus.VALIDATED, data),
        _job("m__b", JobStatus.FAILED, {}),
    ]
    overview = build_overview(jobs)
    assert (overview.non_na_values, overview.value_slots) == (1, 2)
    assert overview.flagged_warning_values == 1  # model-level issue has no field
    assert overview.warning_records == 3
    assert overview.error_records == 0


def test_acquisition_separates_automatic_manual_and_missing(tmp_path: Path) -> None:
    from ui.dashboard import build_acquisition

    shared = {"pdf_path": "x.pdf", "sha256": "abc"}
    jobs = [
        _job("auto", JobStatus.VALIDATED, {"pdf_path": "a.pdf", "sha256": "1"}),
        _job("hand1", JobStatus.VALIDATED, dict(shared)),
        _job("hand2", JobStatus.VALIDATED, dict(shared)),
        _job("none", JobStatus.FAILED, {}),
    ]
    acquisition = build_acquisition(jobs, {"hand1", "hand2"})
    assert acquisition.automatic == ("auto",)
    assert acquisition.manual == ("hand1", "hand2")
    assert acquisition.not_acquired == ("none",)
    assert acquisition.shared_pdfs == (("hand1", "hand2"),)


def test_reason_and_field_labels_translate_for_display_only() -> None:
    from ui.dashboard import field_label, translate_reason

    raw = "quote contains family/ceiling phrasing ('up to'); verify value applies to target model"
    assert translate_reason(raw, language="fr").startswith("La citation contient")
    assert "('up to')" in translate_reason(raw, language="fr")
    assert translate_reason(raw, language="en") == raw
    assert translate_reason("unknown text", language="fr") == "unknown text"
    assert field_label("max_clock_mhz", language="fr") == "Fréquence max (MHz)"
    assert field_label("rated_ac_power", language="fr") == "Puissance AC (W)"
    assert field_label("not_a_schema_field", language="fr") == "not_a_schema_field"


def test_arrow_table_never_needs_pandas() -> None:
    from ui.dashboard import arrow_table

    table = arrow_table([{"a": 1, "b": "x"}, {"a": "—", "b": None}])
    assert table.column_names == ["a", "b"]
    assert table.column("a").to_pylist() == ["1", "—"]  # mixed types become text


def _write_eval(folder: Path) -> None:
    folder.mkdir()
    header = "field;support;tp;wrong_values;fn;fp;tn;page_checked;page_matches"
    (folder / "eval_summary.csv").write_text(
        f"{header}\nOVERALL;90;27;6;43;6;8;33;17\n", encoding="utf-8"
    )
    rows = ["model_id;field;expected;predicted"]
    rows += [f"m{i};architecture;long {i};short {i}" for i in range(5)]
    rows.append("m9;gpio_count;30;36")
    (folder / "eval_mismatches.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")


def test_supplement_scores_match_annex_and_require_matching_files(tmp_path: Path) -> None:
    import yaml

    from ui.dashboard import load_supplement

    folder = tmp_path / "eval_mcu10_v2"
    _write_eval(folder)
    config = {
        "evaluations": {
            "eval_mcu10_v2": {
                "source": "annex",
                "ambiguous_cells": [{"runner_class": "fp"}] * 3 + [{"runner_class": "tn"}] * 3,
                "accepted_mismatches": [
                    {"model_id": f"m{i}", "field": "architecture"} for i in range(5)
                ],
            }
        }
    }
    path = tmp_path / "supplement.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    supplement = load_supplement(load_evaluation(folder), path)
    assert supplement is not None
    assert supplement.strict_excluded.precision == (27, 36)  # 75.0 %
    assert supplement.semantic_excluded.precision == (32, 36)  # 88.9 %
    assert supplement.semantic_excluded.recall == (32, 76)  # 42.1 %
    assert supplement.strict_excluded.na_correctness == (5, 8)
    assert [m.field for m in supplement.remaining_mismatches] == ["gpio_count"]

    # Unlisted folder, or a decision absent from the runner files: nothing shown.
    other = tmp_path / "eval_other"
    _write_eval(other)
    assert load_supplement(load_evaluation(other), path) is None
    config["evaluations"]["eval_mcu10_v2"]["accepted_mismatches"].append(
        {"model_id": "zz", "field": "architecture"}
    )
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    assert load_supplement(load_evaluation(folder), path) is None
