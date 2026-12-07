"""Read-only batch dashboard for persisted runs and evaluation folders (Streamlit).

Run with::

    python -m streamlit run ui/dashboard.py

The dashboard only reads: every job store is opened with
``SQLiteJobStore(..., read_only=True)``, and PDFs are opened with PyMuPDF to
render the cited page. No network call, no LLM call, no file is created or
modified. The data layout is the one persisted by ``orchestrator/pipeline.py``
(``extraction``, ``validation.values/issues/field_status``, ``pdf_path``,
``datasheet_url`` and the flat ``*_latency_s`` keys), and the long-format rows
come from ``orchestrator.pipeline.result_rows`` so the proof table matches the
CSV export exactly.

Evaluation folders are read straight from the files written by ``eval/runner``
(``eval_summary.csv``, ``eval_models.csv``, ``eval_mismatches.csv``). The
optional ``manual_models.txt`` next to a ``jobs.sqlite`` lists model ids that
were supplied by hand; without it, the extra column stays hidden.
"""

from __future__ import annotations

import csv
import html
import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pymupdf

from adapters.sources_loader import SourcesError, load_sources
from adapters.sqlite_job_store import SQLiteJobStore
from agents.sources import SourceRules, host_of
from config import DEFAULT_SOURCES_PATH
from domain.jobs import JobStatus
from domain.models import NA, JobState
from orchestrator.pipeline import result_rows

# Flat latency keys written by the pipeline, in pipeline order.
STEP_LATENCY_KEYS: dict[str, str] = {
    "search": "search_latency_s",
    "download": "download_latency_s",
    "extraction": "extraction_latency_s",
    "validation": "validation_latency_s",
}

PROOF_LABELS: dict[str, str] = {
    "field": "Field",
    "value": "Value",
    "unit": "Unit",
    "page": "Page",
    "snippet": "Snippet (proof)",
    "status": "Status",
    "reason": "Reason",
}

SOURCE_BADGES: dict[str, str] = {
    "official": "badge-official",
    "aggregator": "badge-aggregator",
}

# Files written by ``eval.runner.export_report`` (semicolon-separated CSV).
EVAL_SUMMARY_FILE = "eval_summary.csv"
EVAL_MODELS_FILE = "eval_models.csv"
EVAL_MISMATCHES_FILE = "eval_mismatches.csv"

# Optional file next to ``jobs.sqlite``: one model id per line.
MANUAL_MODELS_FILE = "manual_models.txt"


# ------------------------------------------------------------------ batch loading


def find_batch_folders(base: Path) -> list[Path]:
    """Subfolders of ``base`` that contain a ``jobs.sqlite`` file, sorted by name."""
    if not base.is_dir():
        return []
    try:
        children = sorted(base.iterdir())
    except OSError:
        return []
    return [p for p in children if p.is_dir() and (p / "jobs.sqlite").is_file()]


def load_jobs(db_path: Path) -> list[JobState]:
    """Read every job of one store; the SQLite file is opened read-only."""
    store = SQLiteJobStore(db_path, read_only=True)
    try:
        return store.list_jobs()
    finally:
        store.close()


def find_eval_folders(base: Path) -> list[Path]:
    """Subfolders of ``base`` that contain ``eval_summary.csv``, sorted by name."""
    if not base.is_dir():
        return []
    try:
        children = sorted(base.iterdir())
    except OSError:
        return []
    return [p for p in children if p.is_dir() and (p / EVAL_SUMMARY_FILE).is_file()]


def load_manual_models(path: Path) -> set[str] | None:
    """Model ids listed in ``manual_models.txt``; ``None`` when the file is absent.

    Blank lines and ``#`` comments are ignored. An unreadable file degrades to
    ``None`` so the dashboard hides the optional column instead of crashing.
    """
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return None
    return {
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    }


def load_rules(path: Path | str = DEFAULT_SOURCES_PATH) -> SourceRules | None:
    """Load ``config/sources.yaml``; ``None`` when missing or invalid (badges degrade)."""
    try:
        return load_sources(path)
    except SourcesError:
        return None


def resolve_pdf_path(raw: str | None, folder: Path | None = None) -> Path | None:
    """Best guess of a stored ``pdf_path``: absolute, CWD-relative, then batch-relative."""
    if not raw:
        return None
    path = Path(raw)
    if path.is_absolute():
        return path
    if (Path.cwd() / path).is_file():
        return Path.cwd() / path
    if folder is not None:
        for candidate in (folder / path, folder / "pdfs" / path.name):
            if candidate.is_file():
                return candidate
    return path


# ---------------------------------------------------------------------- overview


def _as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _as_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


@dataclass(frozen=True)
class Overview:
    """Batch-level numbers computed from stored job data only."""

    total_models: int
    validated: int
    validated_pct: float
    failed: int
    not_found: int
    warning_count: int
    error_count: int
    total_tokens: int
    total_time_s: float
    status_counts: dict[str, int]
    step_totals: dict[str, float]
    step_counts: dict[str, int]

    @property
    def step_means(self) -> dict[str, float]:
        return {
            step: (self.step_totals[step] / count if count else 0.0)
            for step, count in self.step_counts.items()
        }


def build_overview(jobs: list[JobState]) -> Overview:
    """Aggregate statuses, validation flags, tokens and measured step latency."""
    counts = Counter(job.status.value for job in jobs)
    status_counts = {status.value: counts.get(status.value, 0) for status in JobStatus}
    warning_count = 0
    error_count = 0
    tokens = 0
    step_totals = dict.fromkeys(STEP_LATENCY_KEYS, 0.0)
    step_counts = dict.fromkeys(STEP_LATENCY_KEYS, 0)
    for job in jobs:
        validation = job.data.get("validation")
        if isinstance(validation, dict):
            warning_count += _as_int(validation.get("warning_count"))
            error_count += _as_int(validation.get("error_count"))
        tokens += _as_int(job.data.get("extraction_tokens_in"))
        tokens += _as_int(job.data.get("extraction_tokens_out"))
        tokens += _as_int(job.data.get("search_llm_tokens"))
        for step, key in STEP_LATENCY_KEYS.items():
            if job.data.get(key) is None:
                continue
            step_totals[step] += _as_float(job.data[key])
            step_counts[step] += 1
    total = len(jobs)
    validated = status_counts[JobStatus.VALIDATED.value]
    return Overview(
        total_models=total,
        validated=validated,
        validated_pct=(100.0 * validated / total) if total else 0.0,
        failed=status_counts[JobStatus.FAILED.value],
        not_found=status_counts[JobStatus.NOT_FOUND.value],
        warning_count=warning_count,
        error_count=error_count,
        total_tokens=tokens,
        total_time_s=sum(step_totals.values()),
        status_counts=status_counts,
        step_totals=step_totals,
        step_counts=step_counts,
    )


# ------------------------------------------------------------------------ models


@dataclass(frozen=True)
class ModelRow:
    model_id: str
    label: str
    status: str
    attempts: int
    host: str
    source_kind: str  # "official" | "aggregator" | "unknown"
    pdf_path: str
    pdf_exists: bool
    failure_reason: str
    supplied_manually: bool = False


def source_kind(manufacturer: str, host: str, rules: SourceRules | None) -> str:
    """Classify the datasheet host with the rules from ``config/sources.yaml``."""
    if not host or rules is None:
        return "unknown"
    if rules.is_official(manufacturer, host):
        return "official"
    if rules.is_aggregator(host):
        return "aggregator"
    return "unknown"


def build_model_rows(
    jobs: list[JobState],
    rules: SourceRules | None = None,
    *,
    folder: Path | None = None,
    manual_ids: set[str] | None = None,
) -> list[ModelRow]:
    """One display row per model, taken from the stored acquisition metadata.

    ``manual_ids`` comes from the optional ``manual_models.txt``; ``None`` means
    the file is absent and the "supplied manually" column stays hidden.
    """
    rows: list[ModelRow] = []
    for job in jobs:
        url = job.data.get("datasheet_url") or ""
        host = host_of(url) if url else ""
        raw_pdf = job.data.get("pdf_path") or ""
        pdf = resolve_pdf_path(raw_pdf, folder)
        rows.append(
            ModelRow(
                model_id=job.model_id,
                label=f"{job.manufacturer} {job.model}".strip(),
                status=job.status.value,
                attempts=job.attempts,
                host=host,
                source_kind=source_kind(job.manufacturer, host, rules),
                pdf_path=str(pdf) if pdf is not None else "",
                pdf_exists=bool(pdf is not None and pdf.is_file()),
                failure_reason=job.last_error or "",
                supplied_manually=bool(manual_ids and job.model_id in manual_ids),
            )
        )
    return rows


def status_options(rows: list[ModelRow]) -> list[str]:
    """Statuses present in ``rows``, in pipeline order (no duplicates)."""
    present = {row.status for row in rows}
    return [status.value for status in JobStatus if status.value in present]


def filter_model_rows(rows: list[ModelRow], status: str | None) -> list[ModelRow]:
    """Rows matching ``status``; ``None`` or ``"All"`` keeps everything."""
    if not status or status == "All":
        return list(rows)
    return [row for row in rows if row.status == status]


# ----------------------------------------------------------------------- quality


@dataclass(frozen=True)
class FieldCoverage:
    """Non-NA count for one field, relative to the models that were validated."""

    field: str
    non_na: int
    validated_models: int
    coverage: float


@dataclass(frozen=True)
class QualitySummary:
    total_models: int
    validated_models: int
    coverage: tuple[FieldCoverage, ...]
    na_everywhere: tuple[str, ...]
    warnings_by_reason: tuple[tuple[str, int], ...]
    warnings_by_model: tuple[tuple[str, int], ...]
    warning_total: int


def _validated_values(job: JobState) -> dict[str, Any] | None:
    """Stored post-validation values, or ``None`` when validation never ran."""
    validation = job.data.get("validation")
    if not isinstance(validation, dict):
        return None
    values = validation.get("values")
    return values if isinstance(values, dict) else None


def build_quality(jobs: list[JobState]) -> QualitySummary:
    """Per-field coverage over validated models and warning groups.

    The denominator is the number of models that have stored validation values,
    never the whole batch: a FAILED or NOT_FOUND model can never carry a value.
    """
    validated = [job for job in jobs if _validated_values(job) is not None]
    non_na: dict[str, int] = {}
    field_order: list[str] = []
    for job in validated:
        values = _validated_values(job) or {}
        for field, entry in values.items():
            if field not in non_na:
                non_na[field] = 0
                field_order.append(field)
            value = entry.get("value") if isinstance(entry, dict) else entry
            if value not in (None, NA):
                non_na[field] += 1

    denominator = len(validated)
    coverage = [
        FieldCoverage(
            field=field,
            non_na=non_na[field],
            validated_models=denominator,
            coverage=(non_na[field] / denominator) if denominator else 0.0,
        )
        for field in field_order
    ]
    coverage.sort(key=lambda item: (item.coverage, item.field))
    na_everywhere = tuple(sorted(field for field in field_order if non_na[field] == 0))

    by_reason: Counter[str] = Counter()
    by_model: Counter[str] = Counter()
    for job in jobs:
        validation = job.data.get("validation")
        if not isinstance(validation, dict):
            continue
        for issue in validation.get("issues", []) or []:
            if not isinstance(issue, dict):
                continue
            if str(issue.get("severity", "")).upper() != "WARNING":
                continue
            reason = str(issue.get("reason") or "(no reason recorded)").strip()
            by_reason[reason or "(no reason recorded)"] += 1
            by_model[job.model_id] += 1

    return QualitySummary(
        total_models=len(jobs),
        validated_models=denominator,
        coverage=tuple(coverage),
        na_everywhere=na_everywhere,
        warnings_by_reason=tuple(sorted(by_reason.items(), key=lambda item: (-item[1], item[0]))),
        warnings_by_model=tuple(sorted(by_model.items(), key=lambda item: (-item[1], item[0]))),
        warning_total=sum(by_reason.values()),
    )


# -------------------------------------------------------------------- evaluation


@dataclass(frozen=True)
class EvalField:
    """One row of ``eval_summary.csv`` (a schema field or ``OVERALL``)."""

    field: str
    support: int
    tp: int
    wrong_values: int
    fn: int
    fp: int
    tn: int
    page_checked: int
    page_matches: int
    warnings: int
    ocr_warnings: int
    precision: float | None
    recall: float | None
    na_correctness: float | None
    page_accuracy: float | None


@dataclass(frozen=True)
class EvalModel:
    """One row of ``eval_models.csv``."""

    model_id: str
    status: str
    pdf_file: str
    error: str
    warnings: int
    wrong_values: int
    page_accuracy: float | None
    ocr_notes: str
    pages_sent: str
    page_selection_note: str


@dataclass(frozen=True)
class EvalMismatch:
    """One row of ``eval_mismatches.csv`` (a wrong predicted value)."""

    model_id: str
    field: str
    expected: str
    predicted: str
    expected_unit: str
    predicted_unit: str
    expected_page: str
    predicted_page: str


@dataclass(frozen=True)
class EvaluationData:
    """Everything the Evaluation tab needs, read from one evaluation folder."""

    folder: Path
    fields: tuple[EvalField, ...]
    models: tuple[EvalModel, ...]
    mismatches: tuple[EvalMismatch, ...]

    @property
    def overall(self) -> EvalField:
        found = next((item for item in self.fields if item.field.upper() == "OVERALL"), None)
        return found if found is not None else _aggregate_eval_fields(self.fields)


def _read_eval_csv(path: Path, required: tuple[str, ...]) -> list[dict[str, str]]:
    """Read a semicolon-separated evaluation CSV, raising a readable ``ValueError``."""
    if not path.is_file():
        raise ValueError(f"{path.name} not found in {path.parent}")
    try:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle, delimiter=";")
            if not reader.fieldnames:
                raise ValueError(f"{path.name} is empty in {path.parent}")
            headers = {(name or "").strip() for name in reader.fieldnames}
            missing = [column for column in required if column not in headers]
            if missing:
                raise ValueError(f"{path.name}: missing column(s) {', '.join(missing)}")
            return [
                {
                    (key or "").strip(): (value.strip() if isinstance(value, str) else "")
                    for key, value in row.items()
                    if key is not None
                }
                for row in reader
            ]
    except OSError as exc:  # pragma: no cover - unusual permissions
        raise ValueError(f"cannot read {path.name}: {exc}") from exc


def _opt_float(raw: Any) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip().replace(",", ".")
    if not text or text.upper() in {"NA", "N/A", "NONE", "NAN"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _opt_int(raw: Any) -> int:
    value = _opt_float(raw)
    return int(value) if value is not None else 0


def _ratio(num: int, den: int) -> float | None:
    return round(num / den, 4) if den > 0 else None


def _eval_field(row: dict[str, str]) -> EvalField:
    tp = _opt_int(row.get("tp"))
    wrong = _opt_int(row.get("wrong_values"))
    fn = _opt_int(row.get("fn"))
    fp = _opt_int(row.get("fp"))
    tn = _opt_int(row.get("tn"))
    page_checked = _opt_int(row.get("page_checked"))
    page_matches = _opt_int(row.get("page_matches"))
    precision = _opt_float(row.get("precision"))
    recall = _opt_float(row.get("recall"))
    na_correctness = _opt_float(row.get("na_correctness"))
    page_accuracy = _opt_float(row.get("page_accuracy"))
    return EvalField(
        field=str(row.get("field") or "").strip(),
        support=_opt_int(row.get("support")),
        tp=tp,
        wrong_values=wrong,
        fn=fn,
        fp=fp,
        tn=tn,
        page_checked=page_checked,
        page_matches=page_matches,
        warnings=_opt_int(row.get("warnings")),
        ocr_warnings=_opt_int(row.get("ocr_warnings")),
        precision=precision if precision is not None else _ratio(tp, tp + wrong + fp),
        recall=recall if recall is not None else _ratio(tp, tp + wrong + fn),
        na_correctness=(na_correctness if na_correctness is not None else _ratio(tn, tn + fp)),
        page_accuracy=(
            page_accuracy if page_accuracy is not None else _ratio(page_matches, page_checked)
        ),
    )


def _aggregate_eval_fields(fields: tuple[EvalField, ...]) -> EvalField:
    """Fallback ``OVERALL`` row when the CSV has no OVERALL line."""
    tp = sum(item.tp for item in fields)
    wrong = sum(item.wrong_values for item in fields)
    fn = sum(item.fn for item in fields)
    fp = sum(item.fp for item in fields)
    tn = sum(item.tn for item in fields)
    page_checked = sum(item.page_checked for item in fields)
    page_matches = sum(item.page_matches for item in fields)
    return EvalField(
        field="OVERALL",
        support=sum(item.support for item in fields),
        tp=tp,
        wrong_values=wrong,
        fn=fn,
        fp=fp,
        tn=tn,
        page_checked=page_checked,
        page_matches=page_matches,
        warnings=sum(item.warnings for item in fields),
        ocr_warnings=sum(item.ocr_warnings for item in fields),
        precision=_ratio(tp, tp + wrong + fp),
        recall=_ratio(tp, tp + wrong + fn),
        na_correctness=_ratio(tn, tn + fp),
        page_accuracy=_ratio(page_matches, page_checked),
    )


def load_evaluation(folder: Path) -> EvaluationData:
    """Read one evaluation folder written by ``eval.runner.export_report``."""
    summary_rows = _read_eval_csv(folder / EVAL_SUMMARY_FILE, ("field",))
    if not summary_rows:
        raise ValueError(f"{EVAL_SUMMARY_FILE} is empty in {folder}")
    fields = tuple(_eval_field(row) for row in summary_rows)

    model_rows: tuple[EvalModel, ...] = ()
    models_path = folder / EVAL_MODELS_FILE
    if models_path.is_file():
        raw_models = _read_eval_csv(models_path, ("model_id", "status"))
        model_rows = tuple(
            EvalModel(
                model_id=str(row.get("model_id") or ""),
                status=str(row.get("status") or ""),
                pdf_file=str(row.get("pdf_file") or ""),
                error=str(row.get("error") or ""),
                warnings=_opt_int(row.get("warnings")),
                wrong_values=_opt_int(row.get("wrong_values")),
                page_accuracy=_opt_float(row.get("page_accuracy")),
                ocr_notes=str(row.get("ocr_notes") or ""),
                pages_sent=str(row.get("pages_sent") or ""),
                page_selection_note=str(row.get("page_selection_note") or ""),
            )
            for row in raw_models
        )

    mismatch_rows: tuple[EvalMismatch, ...] = ()
    mismatches_path = folder / EVAL_MISMATCHES_FILE
    if mismatches_path.is_file():
        raw_mismatches = _read_eval_csv(
            mismatches_path, ("model_id", "field", "expected", "predicted")
        )
        mismatch_rows = tuple(
            EvalMismatch(
                model_id=str(row.get("model_id") or ""),
                field=str(row.get("field") or ""),
                expected=str(row.get("expected") or ""),
                predicted=str(row.get("predicted") or ""),
                expected_unit=str(row.get("expected_unit") or ""),
                predicted_unit=str(row.get("predicted_unit") or ""),
                expected_page=str(row.get("expected_page") or ""),
                predicted_page=str(row.get("predicted_page") or ""),
            )
            for row in raw_mismatches
        )

    return EvaluationData(
        folder=folder,
        fields=fields,
        models=model_rows,
        mismatches=mismatch_rows,
    )


def format_pct(value: float | None) -> str:
    """Ratio (0..1) as a percentage; ``None`` means not measurable."""
    return "N/A" if value is None else f"{value:.1%}"


def compare_eval_fields(first: EvaluationData, second: EvaluationData) -> list[dict[str, object]]:
    """Per-field metric deltas (second minus first), with ``OVERALL`` last."""
    first_by = {item.field: item for item in first.fields}
    second_by = {item.field: item for item in second.fields}
    order = [item.field for item in first.fields]
    order.extend(item.field for item in second.fields if item.field not in first_by)

    rows: list[dict[str, object]] = []
    for field in order:
        a = first_by.get(field)
        b = second_by.get(field)
        row: dict[str, object] = {"field": field}
        for metric in ("precision", "recall", "na_correctness", "page_accuracy"):
            value_a = getattr(a, metric) if a is not None else None
            value_b = getattr(b, metric) if b is not None else None
            row[f"{metric}_a"] = value_a
            row[f"{metric}_b"] = value_b
            row[f"{metric}_delta"] = (
                value_b - value_a if value_a is not None and value_b is not None else None
            )
        for metric in ("warnings", "wrong_values"):
            same_a = getattr(a, metric) if a is not None else None
            same_b = getattr(b, metric) if b is not None else None
            row[f"{metric}_a"] = same_a
            row[f"{metric}_b"] = same_b
            row[f"{metric}_delta"] = (
                same_b - same_a if same_a is not None and same_b is not None else None
            )
        rows.append(row)

    rows.sort(key=lambda row: str(row["field"]).upper() == "OVERALL")
    return rows


@dataclass(frozen=True)
class RunComparison:
    """Two job stores side by side plus the models whose status differs."""

    first: Overview
    second: Overview
    status_differences: tuple[dict[str, str], ...]


def compare_runs(first: list[JobState], second: list[JobState]) -> RunComparison:
    """Summarize two pipeline runs and list status differences (absent counts)."""
    statuses_a = {job.model_id: job.status.value for job in first}
    statuses_b = {job.model_id: job.status.value for job in second}
    differences = []
    for model_id in sorted(set(statuses_a) | set(statuses_b)):
        status_a = statuses_a.get(model_id, "absent")
        status_b = statuses_b.get(model_id, "absent")
        if status_a != status_b:
            differences.append({"model_id": model_id, "status_a": status_a, "status_b": status_b})
    return RunComparison(
        first=build_overview(first),
        second=build_overview(second),
        status_differences=tuple(differences),
    )


# ------------------------------------------------------------------------- proof


def build_proof_rows(job: JobState) -> list[dict[str, object]]:
    """Field/value/proof rows for one model, identical to the CSV export rows."""
    return result_rows([job])


def display_value(value: object) -> str:
    """Render a stored scalar; a missing value is the literal ``NA``."""
    if value is None or value == NA:
        return "NA"
    return str(value)


def _highlight(page: Any, snippet: str | None, limit: int) -> int:
    """Highlight every occurrence of ``snippet`` on ``page``; returns the hit count."""
    if not snippet or not snippet.strip():
        return 0
    queries = [snippet]
    collapsed = " ".join(snippet.split())
    if collapsed != snippet:
        queries.append(collapsed)
    queries.extend(line.strip() for line in snippet.splitlines() if line.strip())
    seen: set[tuple[float, float, float, float]] = set()
    hits = 0
    for query in queries:
        try:
            rects = page.search_for(query)
        except Exception:  # noqa: BLE001 - an invalid query must not break the page
            continue
        for rect in rects:
            key = (round(rect.x0, 1), round(rect.y0, 1), round(rect.x1, 1), round(rect.y1, 1))
            if key in seen:
                continue
            seen.add(key)
            annot = page.add_highlight_annot(rect)
            if annot is not None:
                annot.update()
            hits += 1
            if hits >= limit:
                return hits
        if hits:
            break  # the first query that matched is enough
    return hits


def render_page_png(
    pdf_path: Path,
    page_number: int,
    snippet: str | None = None,
    *,
    dpi: int = 110,
    max_highlights: int = 20,
) -> tuple[bytes | None, int]:
    """PNG bytes of one 1-based page plus the number of highlighted snippets.

    Returns ``(None, 0)`` for a missing/unreadable file, an out-of-range page or
    a rendering error, so callers can show a message instead of a traceback.
    """
    if not pdf_path.is_file():
        return None, 0
    try:
        doc = pymupdf.open(pdf_path)
    except Exception:  # noqa: BLE001 - corrupted PDFs are expected in a batch
        return None, 0
    try:
        if page_number < 1 or page_number > doc.page_count:
            return None, 0
        page = doc.load_page(page_number - 1)
        hits = _highlight(page, snippet, max_highlights)
        return page.get_pixmap(dpi=dpi).tobytes("png"), hits
    except Exception:  # noqa: BLE001 - rendering must never crash the dashboard
        return None, 0
    finally:
        doc.close()


# ---------------------------------------------------------------------------- UI


def _inject_style() -> None:
    import streamlit as st

    st.markdown(
        """
        <style>
        .dash-badge {
            display: inline-block;
            padding: 0.15rem 0.55rem;
            border-radius: 999px;
            font-size: 0.78rem;
            font-weight: 600;
            margin-left: 0.35rem;
        }
        .badge-official {
            background: rgba(16, 185, 129, 0.16);
            color: #047857;
            border: 1px solid rgba(16, 185, 129, 0.45);
        }
        .badge-aggregator {
            background: rgba(245, 158, 11, 0.16);
            color: #B45309;
            border: 1px solid rgba(245, 158, 11, 0.45);
        }
        .dash-flag { color: #B91C1C; font-size: 0.82rem; }
        .dash-table { width: 100%; border-collapse: collapse; font-size: 0.92rem; }
        .dash-table th {
            text-align: left;
            padding: 0.55rem 0.7rem;
            border-bottom: 1px solid rgba(148, 163, 184, 0.45);
            font-size: 0.8rem;
            text-transform: uppercase;
            letter-spacing: 0.03em;
        }
        .dash-table td {
            padding: 0.55rem 0.7rem;
            border-bottom: 1px solid rgba(148, 163, 184, 0.18);
            vertical-align: top;
        }
        .dash-error-text { color: #B91C1C; font-size: 0.86rem; }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _render_overview(st: Any, overview: Overview) -> None:
    import pandas as pd

    first = st.columns(4)
    first[0].metric("Models", overview.total_models)
    first[1].metric("Validated", f"{overview.validated_pct:.0f}%")
    first[2].metric("FAILED", overview.failed)
    first[3].metric("NOT_FOUND", overview.not_found)

    second = st.columns(3)
    second[0].metric("Warnings", overview.warning_count)
    second[1].metric("Errors", overview.error_count)
    second[2].metric("Total tokens", f"{overview.total_tokens:,}")

    st.caption(
        f"Total measured time: {overview.total_time_s:.2f} s "
        f"({overview.validated} of {overview.total_models} models validated)."
    )

    st.subheader("Models per status")
    status_frame = pd.DataFrame(
        {
            "status": list(overview.status_counts),
            "models": list(overview.status_counts.values()),
        }
    )
    st.bar_chart(status_frame, x="status", y="models", height=280)

    st.subheader("Latency per step")
    latency_rows = [
        {
            "step": step,
            "total (s)": round(overview.step_totals[step], 3),
            "mean (s)": round(overview.step_means[step], 3),
            "samples": overview.step_counts[step],
        }
        for step in STEP_LATENCY_KEYS
    ]
    st.dataframe(latency_rows, hide_index=True, width="stretch")
    st.bar_chart(
        pd.DataFrame(latency_rows),
        x="step",
        y="mean (s)",
        height=260,
    )


def _render_models(st: Any, rows: list[ModelRow], *, manual: set[str] | None = None) -> None:
    if not rows:
        st.info("No model rows in this job store.")
        return

    if manual is None:
        st.caption(
            f"Optional {MANUAL_MODELS_FILE} not found: the 'Supplied manually' column is hidden."
        )
    elif not manual:
        st.info(f"{MANUAL_MODELS_FILE} is empty: no model is marked as supplied manually.")
    show_manual = manual is not None

    statuses = ["All", *status_options(rows)]
    chosen = st.selectbox("Status filter", options=statuses, key="status_filter")
    visible = filter_model_rows(rows, chosen)
    st.caption(f"{len(visible)} of {len(rows)} model(s) shown.")
    if not visible:
        st.info(f"No model has status {chosen} in this job store.")
        return

    body: list[str] = []
    for row in visible:
        badge = ""
        if row.source_kind in SOURCE_BADGES:
            badge = (
                f'<span class="dash-badge {SOURCE_BADGES[row.source_kind]}">'
                f"{html.escape(row.source_kind)}</span>"
            )
        source = html.escape(row.host) if row.host else "—"
        if not row.pdf_path:
            pdf = "—"
        elif row.pdf_exists:
            pdf = html.escape(row.pdf_path)
        else:
            pdf = html.escape(row.pdf_path) + ' <span class="dash-flag">(missing)</span>'
        failure = html.escape(row.failure_reason)
        if len(failure) > 120:
            failure = failure[:117] + "…"
        manual_cell = f"<td>{'yes' if row.supplied_manually else 'no'}</td>" if show_manual else ""
        body.append(
            "<tr>"
            f"<td>{html.escape(row.label)}</td>"
            f"<td>{html.escape(row.status)}</td>"
            f"<td>{row.attempts}</td>"
            f"<td>{source}{badge}</td>"
            f"<td>{pdf}</td>"
            f'<td class="dash-error-text">{failure or "—"}</td>'
            f"{manual_cell}"
            "</tr>"
        )

    manual_header = "<th>Supplied manually</th>" if show_manual else ""
    st.markdown(
        '<table class="dash-table"><thead><tr>'
        "<th>Model</th><th>Status</th><th>Attempts</th>"
        "<th>Source</th><th>PDF</th><th>Failure</th>"
        f"{manual_header}"
        "</tr></thead><tbody>" + "".join(body) + "</tbody></table>",
        unsafe_allow_html=True,
    )

    failures = [row for row in visible if row.failure_reason]
    if failures:
        st.subheader("Failure reasons")
        for row in failures:
            with st.expander(f"{row.model_id} — {row.status}"):
                st.text(row.failure_reason)


def _render_quality(st: Any, jobs: list[JobState]) -> None:
    import pandas as pd

    quality = build_quality(jobs)
    if quality.validated_models == 0:
        st.info(
            "No validated model in this batch: extraction/validation did not run, "
            "so per-field coverage cannot be computed."
        )
        return

    st.caption(
        f"Coverage = non-NA values / {quality.validated_models} validated model(s) "
        f"(out of {quality.total_models} models in the batch). Failed models never "
        "count in the denominator."
    )
    coverage_rows = [
        {
            "field": item.field,
            "non-NA": item.non_na,
            "validated models": item.validated_models,
            "coverage (%)": round(item.coverage * 100, 1),
        }
        for item in quality.coverage
    ]
    st.subheader("Per-field coverage")
    st.bar_chart(pd.DataFrame(coverage_rows), x="field", y="coverage (%)", height=320)
    st.dataframe(coverage_rows, hide_index=True, width="stretch")

    if quality.na_everywhere:
        st.warning("NA in every validated model: " + ", ".join(quality.na_everywhere))
    else:
        st.success("Every field has at least one non-NA value.")

    st.subheader("Warnings")
    st.caption(f"{quality.warning_total} warning(s) recorded by validation.")
    if not quality.warnings_by_reason:
        st.info("No validation warning recorded in this batch.")
        return
    left, right = st.columns(2)
    with left:
        st.markdown("**Grouped by reason**")
        st.dataframe(
            [{"reason": reason, "warnings": count} for reason, count in quality.warnings_by_reason],
            hide_index=True,
            width="stretch",
        )
    with right:
        st.markdown("**Grouped by model**")
        st.dataframe(
            [
                {"model_id": model_id, "warnings": count}
                for model_id, count in quality.warnings_by_model
            ],
            hide_index=True,
            width="stretch",
        )


def _format_ratio_delta(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:+.1f} pts"


def _format_int_delta(value: object) -> str:
    if not isinstance(value, int):
        return "—"
    return f"{value:+d}"


def _render_evaluation(st: Any, eval_folders: list[Path]) -> None:
    st.subheader("Evaluation results")
    if not eval_folders:
        st.info(
            "No evaluation folder found. An evaluation folder is a subfolder of the "
            f"data folder that contains {EVAL_SUMMARY_FILE}."
        )
        return

    chosen = st.selectbox(
        "Evaluation folder",
        options=eval_folders,
        format_func=lambda path: path.name,
        key="eval_folder",
    )
    try:
        data = load_evaluation(chosen)
    except (OSError, ValueError) as exc:
        st.error(f"Cannot read evaluation folder {chosen}: {exc}")
        return

    overall = data.overall
    metrics = st.columns(4)
    metrics[0].metric("Precision", format_pct(overall.precision))
    metrics[1].metric("Recall", format_pct(overall.recall))
    metrics[2].metric("NA correctness", format_pct(overall.na_correctness))
    metrics[3].metric("Page accuracy", format_pct(overall.page_accuracy))
    st.caption(
        f"{data.folder.name}: {len(data.models)} model(s) in {EVAL_MODELS_FILE}, "
        f"{overall.support} field value(s) in the reference."
    )

    st.subheader("Per-field metrics")
    st.dataframe(
        [
            {
                "field": item.field,
                "support": item.support,
                "precision": format_pct(item.precision),
                "recall": format_pct(item.recall),
                "NA correctness": format_pct(item.na_correctness),
                "page accuracy": format_pct(item.page_accuracy),
                "wrong values": item.wrong_values,
                "warnings": item.warnings,
            }
            for item in data.fields
        ],
        hide_index=True,
        width="stretch",
    )

    st.subheader("Wrong values")
    if data.mismatches:
        st.dataframe(
            [
                {
                    "model_id": item.model_id,
                    "field": item.field,
                    "expected": item.expected,
                    "predicted": item.predicted,
                    "expected page": item.expected_page or "—",
                    "predicted page": item.predicted_page or "—",
                }
                for item in data.mismatches
            ],
            hide_index=True,
            width="stretch",
        )
    else:
        st.info("No wrong value recorded in this evaluation.")

    ocr = [item for item in data.models if item.ocr_notes]
    st.subheader("OCR warnings")
    if ocr:
        st.dataframe(
            [{"model_id": item.model_id, "notes": item.ocr_notes} for item in ocr],
            hide_index=True,
            width="stretch",
        )
    else:
        st.info("No OCR warning recorded in this evaluation.")

    pages = [item for item in data.models if item.page_selection_note]
    st.subheader("Page-selection warnings")
    if pages:
        st.dataframe(
            [
                {
                    "model_id": item.model_id,
                    "pages sent": item.pages_sent,
                    "note": item.page_selection_note,
                }
                for item in pages
            ],
            hide_index=True,
            width="stretch",
        )
    else:
        st.info("No page-selection warning recorded in this evaluation.")


def _render_compare(st: Any, batches: list[Path], eval_folders: list[Path]) -> None:
    import pandas as pd

    st.subheader("Pipeline runs")
    if len(batches) < 2:
        st.info(
            "At least two folders with a jobs.sqlite are needed to compare pipeline "
            f"runs; {len(batches)} found."
        )
    else:
        first_col, second_col = st.columns(2)
        run_a = first_col.selectbox(
            "Run A",
            options=batches,
            format_func=lambda path: path.name,
            key="compare_run_a",
        )
        run_b = second_col.selectbox(
            "Run B",
            options=batches,
            index=1,
            format_func=lambda path: path.name,
            key="compare_run_b",
        )
        if run_a == run_b:
            st.info("Run A and Run B are the same folder: pick two different runs.")
        else:
            try:
                jobs_a = load_jobs(run_a / "jobs.sqlite")
                jobs_b = load_jobs(run_b / "jobs.sqlite")
            except Exception as exc:  # noqa: BLE001 - show a message, never a traceback
                st.error(f"Cannot read one of the job stores: {type(exc).__name__}: {exc}")
            else:
                comparison = compare_runs(jobs_a, jobs_b)
                label_a = f"A — {run_a.name}"
                label_b = f"B — {run_b.name}"
                st.dataframe(
                    [
                        {
                            "metric": "Models",
                            label_a: comparison.first.total_models,
                            label_b: comparison.second.total_models,
                        },
                        {
                            "metric": "Validated rate",
                            label_a: (
                                f"{comparison.first.validated_pct:.1f}% "
                                f"({comparison.first.validated}/"
                                f"{comparison.first.total_models})"
                            ),
                            label_b: (
                                f"{comparison.second.validated_pct:.1f}% "
                                f"({comparison.second.validated}/"
                                f"{comparison.second.total_models})"
                            ),
                        },
                        {
                            "metric": "Failed models",
                            label_a: comparison.first.failed,
                            label_b: comparison.second.failed,
                        },
                        {
                            "metric": "Warnings",
                            label_a: comparison.first.warning_count,
                            label_b: comparison.second.warning_count,
                        },
                        {
                            "metric": "Errors",
                            label_a: comparison.first.error_count,
                            label_b: comparison.second.error_count,
                        },
                        {
                            "metric": "Tokens",
                            label_a: comparison.first.total_tokens,
                            label_b: comparison.second.total_tokens,
                        },
                        {
                            "metric": "Measured time (s)",
                            label_a: round(comparison.first.total_time_s, 2),
                            label_b: round(comparison.second.total_time_s, 2),
                        },
                    ],
                    hide_index=True,
                    width="stretch",
                )
                st.markdown("**Models whose status differs**")
                if comparison.status_differences:
                    st.dataframe(
                        [
                            {
                                "model_id": item["model_id"],
                                label_a: item["status_a"],
                                label_b: item["status_b"],
                            }
                            for item in comparison.status_differences
                        ],
                        hide_index=True,
                        width="stretch",
                    )
                else:
                    st.success("Both runs have the same status for every model.")

    st.subheader("Evaluation folders")
    if len(eval_folders) < 2:
        st.info(
            "At least two evaluation folders are needed to compare metrics; "
            f"{len(eval_folders)} found."
        )
        return
    first_col, second_col = st.columns(2)
    eval_a = first_col.selectbox(
        "Evaluation A",
        options=eval_folders,
        format_func=lambda path: path.name,
        key="compare_eval_a",
    )
    eval_b = second_col.selectbox(
        "Evaluation B",
        options=eval_folders,
        index=1,
        format_func=lambda path: path.name,
        key="compare_eval_b",
    )
    if eval_a == eval_b:
        st.info("Evaluation A and B are the same folder: pick two different folders.")
        return
    try:
        data_a = load_evaluation(eval_a)
        data_b = load_evaluation(eval_b)
    except (OSError, ValueError) as exc:
        st.error(f"Cannot read one of the evaluation folders: {exc}")
        return

    deltas = compare_eval_fields(data_a, data_b)
    st.caption(f"Deltas are B — A ({eval_b.name} minus {eval_a.name}).")
    display_rows = []
    for row in deltas:
        display_rows.append(
            {
                "field": row["field"],
                "precision A": format_pct(row["precision_a"]),
                "precision B": format_pct(row["precision_b"]),
                "Δ precision": _format_ratio_delta(row["precision_delta"]),
                "recall A": format_pct(row["recall_a"]),
                "recall B": format_pct(row["recall_b"]),
                "Δ recall": _format_ratio_delta(row["recall_delta"]),
                "NA A": format_pct(row["na_correctness_a"]),
                "NA B": format_pct(row["na_correctness_b"]),
                "Δ NA": _format_ratio_delta(row["na_correctness_delta"]),
                "page A": format_pct(row["page_accuracy_a"]),
                "page B": format_pct(row["page_accuracy_b"]),
                "Δ page": _format_ratio_delta(row["page_accuracy_delta"]),
                "warnings A": row["warnings_a"],
                "warnings B": row["warnings_b"],
                "Δ warnings": _format_int_delta(row["warnings_delta"]),
            }
        )
    st.dataframe(pd.DataFrame(display_rows), hide_index=True, width="stretch")


def _render_proof(st: Any, jobs: list[JobState], folder: Path) -> None:
    by_id = {j.model_id: j for j in jobs}
    model_id = st.selectbox(
        "Model",
        options=list(by_id),
        format_func=lambda m: f"{by_id[m].manufacturer} {by_id[m].model} ({m})",
    )
    job = by_id[model_id]
    rows = build_proof_rows(job)
    if not rows:
        st.info("No extracted values stored for this model (extraction did not run).")
        return

    st.dataframe(
        [
            {
                PROOF_LABELS["field"]: str(row["field"]),
                PROOF_LABELS["value"]: display_value(row["value"]),
                PROOF_LABELS["unit"]: str(row["unit"] or ""),
                PROOF_LABELS["page"]: "" if row["page"] is None else str(row["page"]),
                PROOF_LABELS["snippet"]: str(row["snippet"] or ""),
                PROOF_LABELS["status"]: str(row["status"] or ""),
                PROOF_LABELS["reason"]: str(row["reason"] or ""),
            }
            for row in rows
        ],
        hide_index=True,
        width="stretch",
    )

    cited = [row for row in rows if row["page"]]
    if not cited:
        st.info("No cited page recorded for this model; nothing to render.")
        return

    labels = [f"{row['field']} — page {row['page']}" for row in cited]
    index = st.selectbox(
        "Evidence to display",
        options=range(len(cited)),
        format_func=lambda i: labels[i],
    )
    chosen = cited[index]
    page_number = _as_int(chosen["page"])
    snippet = chosen["snippet"] if isinstance(chosen["snippet"], str) else None

    pdf_path = resolve_pdf_path(job.data.get("pdf_path"), folder)
    if pdf_path is None:
        st.info("No PDF path recorded for this model.")
        return
    if not pdf_path.is_file():
        st.warning(f"PDF not found on disk: {pdf_path}")
        return

    png, hits = render_page_png(pdf_path, page_number, snippet)
    if png is None:
        st.warning(f"Page {page_number} could not be rendered from {pdf_path.name}.")
        return
    st.image(png, caption=f"{pdf_path.name} — page {page_number}", width="stretch")
    if not snippet:
        st.caption("No snippet stored for this value; the page is shown without highlight.")
    elif hits == 0:
        st.caption("The stored snippet was not found on this page; shown without highlight.")


def main() -> None:
    import streamlit as st

    st.set_page_config(page_title="Datasheet batch dashboard", layout="wide")
    _inject_style()
    st.title("Batch dashboard")
    st.caption("Read-only view of jobs.sqlite batches and eval folders: no network, no writes.")

    default_folder = Path(os.environ.get("DATA_DIR", "data")).expanduser()
    with st.sidebar:
        st.subheader("Batch")
        typed = st.text_input("Data folder", value=str(default_folder))
        folder = Path(typed.strip() or "data").expanduser()
        batches = find_batch_folders(folder)
        selected: Path | None = None
        if batches:
            selected = st.selectbox("Job store", options=batches, format_func=lambda p: p.name)
        st.caption("Subfolders that contain a jobs.sqlite file are listed.")
        eval_count = len(find_eval_folders(folder))
        st.caption(f"Evaluation folders ({EVAL_SUMMARY_FILE}): {eval_count}")

    if not folder.is_dir():
        st.info(f"Data folder not found: {folder}. Type another folder in the sidebar.")
        return

    eval_folders = find_eval_folders(folder)
    if not batches:
        st.info(
            f"No subfolder of {folder} contains a jobs.sqlite file. "
            "Run a batch first, then reload this page. Evaluation and comparison "
            "tabs still work when evaluation folders exist."
        )

    jobs: list[JobState] = []
    load_error = ""
    if selected is not None:
        db_path = selected / "jobs.sqlite"
        try:
            jobs = load_jobs(db_path)
        except Exception as exc:  # noqa: BLE001 - show a message, never a traceback
            load_error = f"Cannot read {db_path}: {type(exc).__name__}: {exc}"
        else:
            if not jobs:
                load_error = f"{db_path} is empty: no model jobs were recorded."

    rules = load_rules()
    if rules is None:
        st.caption("config/sources.yaml is missing or invalid: source badges show no label.")
    else:
        st.caption(f"Source rules: {DEFAULT_SOURCES_PATH.name}")

    manual: set[str] | None = None
    if selected is not None:
        manual = load_manual_models(selected / MANUAL_MODELS_FILE)

    tabs = st.tabs(["Overview", "Models", "Quality", "Proof", "Evaluation", "Compare"])
    tab_overview, tab_models, tab_quality, tab_proof, tab_evaluation, tab_compare = tabs

    with tab_overview:
        if load_error:
            st.error(load_error)
        elif jobs:
            _render_overview(st, build_overview(jobs))
        elif not batches:
            st.caption("No job store selected: run a batch to populate the Overview tab.")

    with tab_models:
        if load_error:
            st.error(load_error)
        elif jobs and selected is not None:
            rows = build_model_rows(jobs, rules, folder=selected, manual_ids=manual)
            _render_models(st, rows, manual=manual)
        elif batches:
            st.info("Pick a job store in the sidebar to list its models.")

    with tab_quality:
        if load_error:
            st.error(load_error)
        elif jobs:
            _render_quality(st, jobs)
        elif batches:
            st.info("Pick a job store in the sidebar to compute per-field coverage.")

    with tab_proof:
        if load_error:
            st.error(load_error)
        elif jobs and selected is not None:
            _render_proof(st, jobs, selected)
        elif batches:
            st.info("Pick a job store in the sidebar to inspect a proof.")

    with tab_evaluation:
        _render_evaluation(st, eval_folders)

    with tab_compare:
        _render_compare(st, batches, eval_folders)


if __name__ == "__main__":
    main()
