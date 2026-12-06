"""Read-only batch dashboard for a persisted ``jobs.sqlite`` batch (Streamlit).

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
"""

from __future__ import annotations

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
    jobs: list[JobState], rules: SourceRules | None = None, *, folder: Path | None = None
) -> list[ModelRow]:
    """One display row per model, taken from the stored acquisition metadata."""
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
            )
        )
    return rows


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


def _render_models(st: Any, rows: list[ModelRow]) -> None:
    if not rows:
        st.info("No model rows in this job store.")
        return

    body: list[str] = []
    for row in rows:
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
        body.append(
            "<tr>"
            f"<td>{html.escape(row.label)}</td>"
            f"<td>{html.escape(row.status)}</td>"
            f"<td>{row.attempts}</td>"
            f"<td>{source}{badge}</td>"
            f"<td>{pdf}</td>"
            f'<td class="dash-error-text">{failure or "—"}</td>'
            "</tr>"
        )

    st.markdown(
        '<table class="dash-table"><thead><tr>'
        "<th>Model</th><th>Status</th><th>Attempts</th>"
        "<th>Source</th><th>PDF</th><th>Failure</th>"
        "</tr></thead><tbody>" + "".join(body) + "</tbody></table>",
        unsafe_allow_html=True,
    )

    failures = [row for row in rows if row.failure_reason]
    if failures:
        st.subheader("Failure reasons")
        for row in failures:
            with st.expander(f"{row.model_id} — {row.status}"):
                st.text(row.failure_reason)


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
    st.caption("Read-only view of a jobs.sqlite batch: no network, no LLM, no writes.")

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

    if not folder.is_dir():
        st.info(f"Data folder not found: {folder}. Type another folder in the sidebar.")
        return
    if not batches:
        st.info(
            f"No subfolder of {folder} contains a jobs.sqlite file. "
            "Run a batch first, then reload this page."
        )
        return
    if selected is None:  # defensive: a selectbox never returns None here
        st.info("Pick a job store in the sidebar.")
        return

    db_path = selected / "jobs.sqlite"
    try:
        jobs = load_jobs(db_path)
    except Exception as exc:  # noqa: BLE001 - show a message, never a traceback
        st.error(f"Cannot read {db_path}: {type(exc).__name__}: {exc}")
        return
    if not jobs:
        st.info(f"{db_path} is empty: no model jobs were recorded.")
        return

    rules = load_rules()
    if rules is None:
        st.caption("config/sources.yaml is missing or invalid: source badges show no label.")
    else:
        st.caption(f"Source rules: {DEFAULT_SOURCES_PATH.name}")

    tab_overview, tab_models, tab_proof = st.tabs(["Overview", "Models", "Proof"])
    with tab_overview:
        _render_overview(st, build_overview(jobs))
    with tab_models:
        _render_models(st, build_model_rows(jobs, rules, folder=selected))
    with tab_proof:
        _render_proof(st, jobs, selected)


if __name__ == "__main__":
    main()
