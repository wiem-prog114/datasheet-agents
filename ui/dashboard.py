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
were supplied by hand; their source badge replaces the failed candidate host.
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

# The single UI dictionary: French first, English second. Persisted evidence,
# model ids, file names and schema field identifiers are data, not UI strings.
TRANSLATIONS: dict[str, tuple[str, str]] = {
    "language": ("Langue", "Language"),
    "fr": ("Français", "Français"),
    "en": ("English", "English"),
    "title": ("Tableau de bord des fiches techniques", "Datasheet batch dashboard"),
    "readonly": (
        "Consultation des résultats enregistrés : aucun réseau, aucun appel LLM, aucune écriture.",
        "Stored results only: no network, no LLM calls, no writes.",
    ),
    "stations": (
        "6 stations : nettoyage → recherche → téléchargement → extraction → validation → rapport.",
        "6 stations: cleaning → search → download → extraction → validation → report.",
    ),
    "batch": ("Lot", "Batch"),
    "data_folder": ("Dossier de données", "Data folder"),
    "job_store": ("Exécution", "Job store"),
    "stores_hint": (
        "Sous-dossiers contenant un fichier jobs.sqlite.",
        "Subfolders containing a jobs.sqlite file.",
    ),
    "eval_count": ("Dossiers d’évaluation : {count}", "Evaluation folders: {count}"),
    "missing_folder": (
        "Dossier introuvable : {path}. Choisissez un autre dossier dans la barre latérale.",
        "Data folder not found: {path}. Choose another folder in the sidebar.",
    ),
    "no_stores": (
        "Aucun sous-dossier de {path} ne contient jobs.sqlite. "
        "Les évaluations enregistrées restent consultables.",
        "No subfolder of {path} contains jobs.sqlite. Stored evaluations remain available.",
    ),
    "unreadable_store": (
        "Impossible de lire la base : {path}. Vérifiez son format et les droits d’accès.",
        "Cannot read job store: {path}. Check its format and access permissions.",
    ),
    "empty_store": ("Aucun modèle enregistré dans {path}.", "No model jobs recorded in {path}."),
    "rules_missing": (
        "Règles de sources absentes ou invalides : "
        "les sources non classées portent le badge « autre ».",
        "Source rules missing or invalid: unclassified sources use the 'other' badge.",
    ),
    "rules": ("Règles de sources : {name}", "Source rules: {name}"),
    "pick_store": (
        "Choisissez une exécution dans la barre latérale.",
        "Pick a job store in the sidebar.",
    ),
    "overview": ("Vue d’ensemble", "Overview"),
    "models": ("Modèles", "Models"),
    "quality": ("Qualité", "Quality"),
    "proof": ("Preuves", "Proof"),
    "evaluation": ("Évaluation", "Evaluation"),
    "compare": ("Comparaison", "Compare"),
    "model": ("Modèle", "Model"),
    "model_id": ("Identifiant du modèle", "Model ID"),
    "status": ("Statut", "Status"),
    "attempts": ("Tentatives", "Attempts"),
    "source": ("Source", "Source"),
    "pdf": ("PDF", "PDF"),
    "failure": ("Échec", "Failure"),
    "field": ("Champ", "Field"),
    "value": ("Valeur", "Value"),
    "unit": ("Unité", "Unit"),
    "page": ("Page", "Page"),
    "snippet": ("Citation (preuve)", "Snippet (proof)"),
    "reason": ("Motif", "Reason"),
    "PENDING": ("En attente", "Pending"),
    "SEARCHED": ("Recherché", "Searched"),
    "DOWNLOADED": ("Téléchargé", "Downloaded"),
    "EXTRACTED": ("Extrait", "Extracted"),
    "VALIDATED": ("Validé", "Validated"),
    "FAILED": ("Échec", "Failed"),
    "NOT_FOUND": ("Introuvable", "Not found"),
    "WARNING": ("Avertissement", "Warning"),
    "ERROR": ("Erreur", "Error"),
    "OK": ("Vérifié", "Verified"),
    "NA": ("Non disponible", "Not available"),
    "absent": ("Absent", "Absent"),
    "official": ("officiel", "official"),
    "aggregator": ("agrégateur", "aggregator"),
    "unknown": ("autre", "other"),
    "manual": ("fourni manuellement", "supplied manually"),
    "missing": ("introuvable", "missing"),
    "All": ("Tous", "All"),
    "warnings": ("Avertissements", "Warnings"),
    "errors": ("Erreurs", "Errors"),
    "tokens": ("Jetons totaux", "Total tokens"),
    "time_caption": (
        "Temps mesuré : {seconds:.2f} s · {validated} modèles validés sur {total}.",
        "Measured time: {seconds:.2f} s · {validated} of {total} models validated.",
    ),
    "status_chart": ("Modèles par statut", "Models per status"),
    "latency": ("Latence par étape", "Latency per step"),
    "step": ("Étape", "Step"),
    "search": ("Recherche", "Search"),
    "download": ("Téléchargement", "Download"),
    "extraction": ("Extraction", "Extraction"),
    "validation": ("Validation", "Validation"),
    "total_s": ("Total (s)", "Total (s)"),
    "mean_s": ("Moyenne (s)", "Mean (s)"),
    "samples": ("Mesures", "Samples"),
    "no_models": ("Aucun modèle dans cette base.", "No model rows in this job store."),
    "manual_empty": (
        "manual_models.txt est vide : aucun modèle fourni manuellement.",
        "manual_models.txt is empty: no model supplied manually.",
    ),
    "status_filter": ("Filtrer par statut", "Status filter"),
    "shown": ("{visible} modèles affichés sur {total}.", "{visible} of {total} models shown."),
    "no_status": ("Aucun modèle avec le statut {status}.", "No model has status {status}."),
    "failure_reasons": ("Motifs d’échec", "Failure reasons"),
    "no_validation": (
        "Aucun modèle validé : la couverture par champ ne peut pas être calculée.",
        "No validated model: per-field coverage cannot be computed.",
    ),
    "coverage_caption": (
        "Couverture = valeurs non NA / {validated} modèles validés sur {total}. "
        "Les modèles sans valeurs validées sont exclus du dénominateur.",
        "Coverage = non-NA values / {validated} validated models out of {total}. "
        "Models without validated values are excluded from the denominator.",
    ),
    "non_na": ("Valeurs non NA", "Non-NA values"),
    "validated_models": ("Modèles validés", "Validated models"),
    "coverage": ("Couverture (%)", "Coverage (%)"),
    "field_coverage": ("Couverture par champ", "Per-field coverage"),
    "all_na": (
        "NA pour tous les modèles validés : {fields}",
        "NA in every validated model: {fields}",
    ),
    "some_values": (
        "Chaque champ possède au moins une valeur non NA.",
        "Every field has at least one non-NA value.",
    ),
    "warning_count": (
        "{count} avertissements enregistrés par la validation.",
        "{count} warnings recorded by validation.",
    ),
    "no_warnings": ("Aucun avertissement de validation.", "No validation warnings."),
    "by_reason": ("Par motif", "Grouped by reason"),
    "by_model": ("Par modèle", "Grouped by model"),
    "no_reason": ("Aucun motif enregistré", "No reason recorded"),
    "eval_results": ("Résultats d’évaluation", "Evaluation results"),
    "no_eval": (
        "Aucun dossier d’évaluation : un sous-dossier doit contenir eval_summary.csv.",
        "No evaluation folder: a subfolder must contain eval_summary.csv.",
    ),
    "eval_folder": ("Dossier d’évaluation", "Evaluation folder"),
    "eval_unreadable": (
        "Impossible de lire l’évaluation dans {path} : CSV absent, vide, invalide ou inaccessible.",
        "Cannot read evaluation in {path}: CSV missing, empty, invalid or inaccessible.",
    ),
    "precision": ("Précision", "Precision"),
    "recall": ("Rappel", "Recall"),
    "na_correctness": ("Exactitude des NA", "NA correctness"),
    "page_accuracy": ("Exactitude des pages", "Page accuracy"),
    "eval_caption": (
        "{name} : {models} modèles dans eval_models.csv ; {support} valeurs de référence.",
        "{name}: {models} models in eval_models.csv; {support} reference values.",
    ),
    "field_metrics": ("Mesures par champ", "Per-field metrics"),
    "support": ("Valeurs de référence", "Reference values"),
    "wrong_values": ("Valeurs incorrectes", "Wrong values"),
    "expected": ("Attendu", "Expected"),
    "predicted": ("Prédit", "Predicted"),
    "expected_page": ("Page attendue", "Expected page"),
    "predicted_page": ("Page prédite", "Predicted page"),
    "no_wrong": ("Aucune valeur incorrecte enregistrée.", "No wrong values recorded."),
    "ocr_warnings": ("Avertissements OCR", "OCR warnings"),
    "notes": ("Notes", "Notes"),
    "no_ocr": ("Aucun avertissement OCR enregistré.", "No OCR warnings recorded."),
    "page_warnings": ("Avertissements de sélection des pages", "Page-selection warnings"),
    "pages_sent": ("Pages envoyées", "Pages sent"),
    "no_page_warnings": (
        "Aucun avertissement de sélection des pages.",
        "No page-selection warnings.",
    ),
    "runs": ("Exécutions du pipeline", "Pipeline runs"),
    "compare_caution": (
        "Des exécutions portant sur des nombres de modèles différents "
        "ne constituent pas une comparaison à périmètre égal.",
        "Runs with different numbers of models are not like-for-like comparisons.",
    ),
    "need_runs": (
        "Deux dossiers contenant jobs.sqlite sont nécessaires ; {count} trouvés.",
        "Two folders containing jobs.sqlite are needed; {count} found.",
    ),
    "run_a": ("Exécution A", "Run A"),
    "run_b": ("Exécution B", "Run B"),
    "same_runs": ("Choisissez deux exécutions différentes.", "Pick two different runs."),
    "metric": ("Indicateur", "Metric"),
    "validated_rate": ("Taux de validation", "Validated rate"),
    "failed_models": ("Modèles en échec", "Failed models"),
    "measured_time": ("Temps mesuré (s)", "Measured time (s)"),
    "status_differences": ("Modèles dont le statut diffère", "Models whose status differs"),
    "same_status": (
        "Les deux exécutions ont les mêmes statuts pour tous les modèles.",
        "Both runs have the same status for every model.",
    ),
    "eval_folders": ("Dossiers d’évaluation", "Evaluation folders"),
    "need_evals": (
        "Deux dossiers d’évaluation sont nécessaires ; {count} trouvés.",
        "Two evaluation folders are needed; {count} found.",
    ),
    "eval_a": ("Évaluation A", "Evaluation A"),
    "eval_b": ("Évaluation B", "Evaluation B"),
    "same_evals": ("Choisissez deux évaluations différentes.", "Pick two different evaluations."),
    "deltas": ("Écarts B − A ({b} moins {a}).", "Deltas B − A ({b} minus {a})."),
    "delta_header": ("Δ {metric}", "Δ {metric}"),
    "side_header": ("{metric} {side}", "{metric} {side}"),
    "snapshot_header": ("{side} — {name}", "{side} — {name}"),
    "ratio_delta": ("{value:+.1f} pts", "{value:+.1f} pts"),
    "OVERALL": ("Ensemble", "Overall"),
    "no_values": ("Aucune valeur extraite pour ce modèle.", "No extracted values for this model."),
    "no_page": ("Aucune page citée pour ce modèle.", "No cited page for this model."),
    "evidence": ("Preuve à afficher", "Evidence to display"),
    "page_label": ("{field} — page {page}", "{field} — page {page}"),
    "no_pdf": ("Aucun chemin PDF enregistré.", "No PDF path recorded."),
    "missing_pdf": ("PDF introuvable : {path}", "PDF not found: {path}"),
    "page_failed": (
        "Impossible d’afficher la page {page} de {name}.",
        "Could not render page {page} of {name}.",
    ),
    "image_caption": ("{name} — page {page}", "{name} — page {page}"),
    "no_snippet": (
        "Aucune citation enregistrée : page affichée sans surlignage.",
        "No stored snippet: page shown without highlight.",
    ),
    "snippet_missing": (
        "Citation introuvable sur cette page : affichage sans surlignage.",
        "Stored snippet not found on this page: shown without highlight.",
    ),
    "unmeasurable": ("N/A", "N/A"),
}

STATUS_COLOURS = {
    "VALIDATED": "green",
    "OK": "green",
    "official": "green",
    "SEARCHED": "orange",
    "DOWNLOADED": "orange",
    "EXTRACTED": "orange",
    "WARNING": "orange",
    "aggregator": "orange",
    "FAILED": "red",
    "ERROR": "red",
    "NOT_FOUND": "grey",
}
PALETTE = {"green": "#047857", "orange": "#b45309", "red": "#b91c1c", "grey": "#475569"}


def tr(key: str, *, language: str | None = None, **values: object) -> str:
    """Translate UI text; language lives in the session, never in a global."""
    if language is None:
        import streamlit as st

        language = st.session_state.get("language", "fr")
    return TRANSLATIONS[key][1 if language == "en" else 0].format(**values)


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

    ``manual_ids`` comes from the optional ``manual_models.txt``; membership
    replaces the candidate host with a manual-provenance badge at display time.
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
    return TRANSLATIONS["unmeasurable"][0] if value is None else f"{value:.1%}"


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
        .badge-green { background: #d1fae5; color: #047857; }
        .badge-orange { background: #fef3c7; color: #b45309; }
        .badge-red { background: #fee2e2; color: #b91c1c; }
        .badge-grey { background: #e2e8f0; color: #475569; }
        .dash-scroll { width: 100%; overflow-x: auto; }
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
            white-space: pre-wrap;
            overflow-wrap: anywhere;
            min-width: 5rem;
            max-width: 34rem;
        }
        .dash-error-text { color: #B91C1C; font-size: 0.86rem; }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _badge(code: str) -> str:
    colour = STATUS_COLOURS.get(code, "grey")
    return f'<span class="dash-badge badge-{colour}">{html.escape(tr(code))}</span>'


def _table(st: Any, headers: list[str], rows: list[list[str]]) -> None:
    """Escaped by callers; HTML tables wrap evidence without truncation."""
    head = "".join(f"<th>{html.escape(tr(key))}</th>" for key in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    st.markdown(
        f'<div class="dash-scroll"><table class="dash-table"><thead><tr>{head}</tr></thead>'
        f"<tbody>{body}</tbody></table></div>",
        unsafe_allow_html=True,
    )


def _frame(st: Any, rows: list[dict[str, object]]) -> None:
    """Translate table headers at the presentation boundary."""
    st.dataframe(
        [{tr(key): value for key, value in row.items()} for row in rows],
        hide_index=True,
        width="stretch",
    )


def _metric(container: Any, key: str, value: object) -> None:
    import streamlit as st

    with container.container(border=True):
        st.metric(tr(key), value)


def _default_index(folders: list[Path], preferred: str, fallback: int = 0) -> int:
    return next((i for i, path in enumerate(folders) if path.name == preferred), fallback)


def _render_overview(st: Any, overview: Overview) -> None:
    import altair as alt
    import pandas as pd

    first = st.columns(4)
    _metric(first[0], "models", overview.total_models)
    _metric(first[1], "VALIDATED", f"{overview.validated_pct:.0f}%")
    _metric(first[2], "FAILED", overview.failed)
    _metric(first[3], "NOT_FOUND", overview.not_found)

    second = st.columns(3)
    _metric(second[0], "warnings", overview.warning_count)
    _metric(second[1], "errors", overview.error_count)
    _metric(second[2], "tokens", f"{overview.total_tokens:,}")

    st.caption(
        tr(
            "time_caption",
            seconds=overview.total_time_s,
            validated=overview.validated,
            total=overview.total_models,
        )
    )

    st.subheader(tr("status_chart"))
    status_frame = pd.DataFrame(
        {
            "status": [tr(code) for code in overview.status_counts],
            "models": list(overview.status_counts.values()),
        }
    )
    colours = [PALETTE[STATUS_COLOURS.get(code, "grey")] for code in overview.status_counts]
    st.altair_chart(
        alt.Chart(status_frame)
        .mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4)
        .encode(
            x=alt.X(
                "status:N",
                title=tr("status"),
                sort=list(status_frame["status"]),
                axis=alt.Axis(labelAngle=-25),
            ),
            y=alt.Y("models:Q", title=tr("models"), axis=alt.Axis(tickMinStep=1)),
            color=alt.Color(
                "status:N",
                legend=None,
                scale=alt.Scale(domain=list(status_frame["status"]), range=colours),
            ),
            tooltip=[
                alt.Tooltip("status:N", title=tr("status")),
                alt.Tooltip("models:Q", title=tr("models")),
            ],
        )
        .properties(height=280),
        width="stretch",
    )

    st.subheader(tr("latency"))
    latency_rows = [
        {
            "step": tr(step),
            "total_s": round(overview.step_totals[step], 3),
            "mean_s": round(overview.step_means[step], 3),
            "samples": overview.step_counts[step],
        }
        for step in STEP_LATENCY_KEYS
    ]
    _frame(st, latency_rows)
    st.bar_chart(
        pd.DataFrame([{tr(k): v for k, v in row.items()} for row in latency_rows]),
        x=tr("step"),
        y=tr("mean_s"),
        color=PALETTE["green"],
        height=260,
    )


def _render_models(st: Any, rows: list[ModelRow], *, manual: set[str] | None = None) -> None:
    if not rows:
        st.info(tr("no_models"))
        return

    if manual is not None and not manual:
        st.info(tr("manual_empty"))
    show_attempts = any(row.attempts != 0 for row in rows)

    statuses = ["All", *status_options(rows)]
    language = st.session_state.get("language", "fr")
    chosen = st.selectbox(
        tr("status_filter"),
        options=statuses,
        format_func=lambda code: tr(code, language=language),
        key="status_filter",
    )
    visible = filter_model_rows(rows, chosen)
    st.caption(tr("shown", visible=len(visible), total=len(rows)))
    if not visible:
        st.info(tr("no_status", status=tr(chosen)))
        return

    body: list[list[str]] = []
    for row in visible:
        # A manually supplied PDF has no successful acquisition URL. Never
        # present its stored failed candidate host as its provenance.
        source = (
            _badge("manual")
            if row.supplied_manually
            else f"{html.escape(row.host)} {_badge(row.source_kind)}"
        )
        if not row.pdf_path:
            pdf = "—"
        else:
            name = row.pdf_path.replace("\\", "/").rsplit("/", 1)[-1]
            pdf = (
                f'<span title="{html.escape(row.pdf_path, quote=True)}">{html.escape(name)}</span>'
            )
            if not row.pdf_exists:
                pdf += f' <span class="dash-flag">({html.escape(tr("missing"))})</span>'
        failure = html.escape(row.failure_reason)
        if len(failure) > 120:
            failure = failure[:117] + "…"
        body.append(
            [html.escape(row.label), _badge(row.status)]
            + ([str(row.attempts)] if show_attempts else [])
            + [source, pdf, failure or "—"]
        )

    _table(
        st,
        ["model", "status"]
        + (["attempts"] if show_attempts else [])
        + ["source", "pdf", "failure"],
        body,
    )

    failures = [row for row in visible if row.failure_reason]
    if failures:
        st.subheader(tr("failure_reasons"))
        for row in failures:
            with st.expander(f"{row.model_id} — {tr(row.status)}"):
                st.markdown(
                    f'<div style="white-space:pre-wrap;overflow-wrap:anywhere">'
                    f"{html.escape(row.failure_reason)}</div>",
                    unsafe_allow_html=True,
                )


def _render_quality(st: Any, jobs: list[JobState]) -> None:
    import pandas as pd

    quality = build_quality(jobs)
    if quality.validated_models == 0:
        st.info(tr("no_validation"))
        return

    st.caption(
        tr("coverage_caption", validated=quality.validated_models, total=quality.total_models)
    )
    coverage_rows = [
        {
            "field": item.field,
            "non_na": item.non_na,
            "validated_models": item.validated_models,
            "coverage": round(item.coverage * 100, 1),
        }
        for item in quality.coverage
    ]
    st.subheader(tr("field_coverage"))
    st.bar_chart(
        pd.DataFrame([{tr(k): v for k, v in row.items()} for row in coverage_rows]),
        x=tr("field"),
        y=tr("coverage"),
        height=320,
        color=PALETTE["green"],
    )
    _frame(st, coverage_rows)

    if quality.na_everywhere:
        st.warning(tr("all_na", fields=", ".join(quality.na_everywhere)))
    else:
        st.success(tr("some_values"))

    st.subheader(tr("warnings"))
    st.caption(tr("warning_count", count=quality.warning_total))
    if not quality.warnings_by_reason:
        st.info(tr("no_warnings"))
        return
    left, right = st.columns(2)
    with left:
        st.markdown(f"**{tr('by_reason')}**")
        _table(
            st,
            ["reason", "warnings"],
            [
                [
                    html.escape(tr("no_reason") if reason == "(no reason recorded)" else reason),
                    str(count),
                ]
                for reason, count in quality.warnings_by_reason
            ],
        )
    with right:
        st.markdown(f"**{tr('by_model')}**")
        _frame(
            st,
            [
                {"model_id": model_id, "warnings": count}
                for model_id, count in quality.warnings_by_model
            ],
        )


def _format_ratio_delta(value: float | None) -> str:
    return "—" if value is None else tr("ratio_delta", value=value * 100)


def _format_int_delta(value: object) -> str:
    if not isinstance(value, int):
        return "—"
    return f"{value:+d}"


def _render_evaluation(st: Any, eval_folders: list[Path]) -> None:
    st.subheader(tr("eval_results"))
    if not eval_folders:
        st.info(tr("no_eval"))
        return

    chosen = st.selectbox(
        tr("eval_folder"),
        options=eval_folders,
        format_func=lambda path: path.name,
        key="eval_folder",
    )
    try:
        data = load_evaluation(chosen)
    except (OSError, ValueError):
        st.error(tr("eval_unreadable", path=chosen))
        return

    overall = data.overall
    metrics = st.columns(4)
    _metric(metrics[0], "precision", format_pct(overall.precision))
    _metric(metrics[1], "recall", format_pct(overall.recall))
    _metric(metrics[2], "na_correctness", format_pct(overall.na_correctness))
    _metric(metrics[3], "page_accuracy", format_pct(overall.page_accuracy))
    st.caption(
        tr("eval_caption", name=data.folder.name, models=len(data.models), support=overall.support)
    )

    st.subheader(tr("field_metrics"))
    _frame(
        st,
        [
            {
                "field": tr("OVERALL") if item.field == "OVERALL" else item.field,
                "support": item.support,
                "precision": format_pct(item.precision),
                "recall": format_pct(item.recall),
                "na_correctness": format_pct(item.na_correctness),
                "page_accuracy": format_pct(item.page_accuracy),
                "wrong_values": item.wrong_values,
                "warnings": item.warnings,
            }
            for item in data.fields
        ],
    )

    st.subheader(tr("wrong_values"))
    if data.mismatches:
        _frame(
            st,
            [
                {
                    "model_id": item.model_id,
                    "field": item.field,
                    "expected": item.expected,
                    "predicted": item.predicted,
                    "expected_page": item.expected_page or "—",
                    "predicted_page": item.predicted_page or "—",
                }
                for item in data.mismatches
            ],
        )
    else:
        st.info(tr("no_wrong"))

    ocr = [item for item in data.models if item.ocr_notes]
    st.subheader(tr("ocr_warnings"))
    if ocr:
        _frame(
            st,
            [{"model_id": item.model_id, "notes": item.ocr_notes} for item in ocr],
        )
    else:
        st.info(tr("no_ocr"))

    pages = [item for item in data.models if item.page_selection_note]
    st.subheader(tr("page_warnings"))
    if pages:
        _frame(
            st,
            [
                {
                    "model_id": item.model_id,
                    "pages_sent": item.pages_sent,
                    "notes": item.page_selection_note,
                }
                for item in pages
            ],
        )
    else:
        st.info(tr("no_page_warnings"))


def _render_compare(st: Any, batches: list[Path], eval_folders: list[Path]) -> None:
    import pandas as pd

    st.subheader(tr("runs"))
    st.caption(tr("compare_caution"))
    if len(batches) < 2:
        st.info(tr("need_runs", count=len(batches)))
    else:
        first_col, second_col = st.columns(2)
        run_a = first_col.selectbox(
            tr("run_a"),
            options=batches,
            index=_default_index(batches, "baseline_mcu30"),
            format_func=lambda path: path.name,
            key="compare_run_a",
        )
        run_b = second_col.selectbox(
            tr("run_b"),
            options=batches,
            index=_default_index(batches, "final_mcu30", 1),
            format_func=lambda path: path.name,
            key="compare_run_b",
        )
        if run_a == run_b:
            st.info(tr("same_runs"))
        else:
            try:
                jobs_a = load_jobs(run_a / "jobs.sqlite")
                jobs_b = load_jobs(run_b / "jobs.sqlite")
            except Exception:  # noqa: BLE001 - show a message, never a traceback
                st.error(tr("unreadable_store", path=f"{run_a} / {run_b}"))
            else:
                comparison = compare_runs(jobs_a, jobs_b)
                label_a = tr("snapshot_header", side="A", name=run_a.name)
                label_b = tr("snapshot_header", side="B", name=run_b.name)
                st.dataframe(
                    [
                        {
                            tr("metric"): tr("models"),
                            label_a: comparison.first.total_models,
                            label_b: comparison.second.total_models,
                        },
                        {
                            tr("metric"): tr("validated_rate"),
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
                            tr("metric"): tr("failed_models"),
                            label_a: comparison.first.failed,
                            label_b: comparison.second.failed,
                        },
                        {
                            tr("metric"): tr("warnings"),
                            label_a: comparison.first.warning_count,
                            label_b: comparison.second.warning_count,
                        },
                        {
                            tr("metric"): tr("errors"),
                            label_a: comparison.first.error_count,
                            label_b: comparison.second.error_count,
                        },
                        {
                            tr("metric"): tr("tokens"),
                            label_a: comparison.first.total_tokens,
                            label_b: comparison.second.total_tokens,
                        },
                        {
                            tr("metric"): tr("measured_time"),
                            label_a: round(comparison.first.total_time_s, 2),
                            label_b: round(comparison.second.total_time_s, 2),
                        },
                    ],
                    hide_index=True,
                    width="stretch",
                )
                st.markdown(f"**{tr('status_differences')}**")
                if comparison.status_differences:
                    _table(
                        st,
                        ["model_id", "run_a", "run_b"],
                        [
                            [
                                html.escape(item["model_id"]),
                                _badge(item["status_a"]),
                                _badge(item["status_b"]),
                            ]
                            for item in comparison.status_differences
                        ],
                    )
                else:
                    st.success(tr("same_status"))

    st.subheader(tr("eval_folders"))
    if len(eval_folders) < 2:
        st.info(tr("need_evals", count=len(eval_folders)))
        return
    first_col, second_col = st.columns(2)
    eval_a = first_col.selectbox(
        tr("eval_a"),
        options=eval_folders,
        format_func=lambda path: path.name,
        key="compare_eval_a",
    )
    eval_b = second_col.selectbox(
        tr("eval_b"),
        options=eval_folders,
        index=1,
        format_func=lambda path: path.name,
        key="compare_eval_b",
    )
    if eval_a == eval_b:
        st.info(tr("same_evals"))
        return
    try:
        data_a = load_evaluation(eval_a)
        data_b = load_evaluation(eval_b)
    except (OSError, ValueError):
        st.error(tr("eval_unreadable", path=f"{eval_a} / {eval_b}"))
        return

    deltas = compare_eval_fields(data_a, data_b)
    st.caption(tr("deltas", b=eval_b.name, a=eval_a.name))
    display_rows = []
    for row in deltas:
        display = {tr("field"): tr("OVERALL") if row["field"] == "OVERALL" else row["field"]}
        for metric in (
            "precision",
            "recall",
            "na_correctness",
            "page_accuracy",
            "warnings",
            "wrong_values",
        ):
            is_ratio = metric not in ("warnings", "wrong_values")
            for side in ("A", "B"):
                value = row[f"{metric}_{side.lower()}"]
                display[tr("side_header", metric=tr(metric), side=side)] = (
                    format_pct(value) if is_ratio else value
                )
            display[tr("delta_header", metric=tr(metric))] = (
                _format_ratio_delta(row[f"{metric}_delta"])
                if is_ratio
                else _format_int_delta(row[f"{metric}_delta"])
            )
        display_rows.append(display)
    st.dataframe(pd.DataFrame(display_rows), hide_index=True, width="stretch")


def _render_proof(st: Any, jobs: list[JobState], folder: Path) -> None:
    by_id = {j.model_id: j for j in jobs}
    model_id = st.selectbox(
        tr("model"),
        options=list(by_id),
        format_func=lambda m: f"{by_id[m].manufacturer} {by_id[m].model} ({m})",
        key="proof_model",
    )
    job = by_id[model_id]
    rows = build_proof_rows(job)
    if not rows:
        st.info(tr("no_values"))
        return

    headers = ["field", "value", "unit", "page", "snippet", "status", "reason"]
    _table(
        st,
        headers,
        [
            [
                _badge(str(row[key]))
                if key == "status" and row[key]
                else html.escape(
                    display_value(row[key])
                    if key == "value"
                    else str(row[key])
                    if row[key] is not None
                    else ""
                )
                for key in headers
            ]
            for row in rows
        ],
    )

    cited = [row for row in rows if row["page"]]
    if not cited:
        st.info(tr("no_page"))
        return

    labels = [tr("page_label", field=row["field"], page=row["page"]) for row in cited]
    index = st.selectbox(
        tr("evidence"),
        options=range(len(cited)),
        format_func=lambda i: labels[i],
        key="proof_evidence",
    )
    chosen = cited[index]
    page_number = _as_int(chosen["page"])
    snippet = chosen["snippet"] if isinstance(chosen["snippet"], str) else None

    pdf_path = resolve_pdf_path(job.data.get("pdf_path"), folder)
    if pdf_path is None:
        st.info(tr("no_pdf"))
        return
    if not pdf_path.is_file():
        st.warning(tr("missing_pdf", path=pdf_path))
        return

    png, hits = render_page_png(pdf_path, page_number, snippet)
    if png is None:
        st.warning(tr("page_failed", page=page_number, name=pdf_path.name))
        return
    st.image(
        png, caption=tr("image_caption", name=pdf_path.name, page=page_number), width="stretch"
    )
    if not snippet:
        st.caption(tr("no_snippet"))
    elif hits == 0:
        st.caption(tr("snippet_missing"))


def main() -> None:
    import streamlit as st

    # Read the previous session's selection before configuring the page title.
    st.set_page_config(page_title=tr("title"), page_icon="📑", layout="wide")
    with st.sidebar:
        st.selectbox(
            tr("language"),
            options=["fr", "en"],
            format_func=lambda code: tr(code, language="fr"),
            key="language",
        )
    _inject_style()
    st.title(tr("title"))
    st.caption(tr("readonly"))
    st.caption(tr("stations"))

    default_folder = Path(os.environ.get("DATA_DIR", "data")).expanduser()
    with st.sidebar:
        st.subheader(tr("batch"))
        typed = st.text_input(tr("data_folder"), value=str(default_folder), key="data_folder")
        folder = Path(typed.strip() or "data").expanduser()
        batches = find_batch_folders(folder)
        selected: Path | None = None
        if batches:
            selected = st.selectbox(
                tr("job_store"),
                options=batches,
                format_func=lambda p: p.name,
                index=_default_index(batches, "final_mcu30"),
                key="job_store",
            )
        st.caption(tr("stores_hint"))
        eval_count = len(find_eval_folders(folder))
        st.caption(tr("eval_count", count=eval_count))

    if not folder.is_dir():
        st.info(tr("missing_folder", path=folder))
        return

    eval_folders = find_eval_folders(folder)
    if not batches:
        st.info(tr("no_stores", path=folder))

    jobs: list[JobState] = []
    load_error = ""
    if selected is not None:
        db_path = selected / "jobs.sqlite"
        try:
            jobs = load_jobs(db_path)
        except Exception:  # noqa: BLE001 - show a message, never a traceback
            load_error = tr("unreadable_store", path=db_path)
        else:
            if not jobs:
                load_error = tr("empty_store", path=db_path)

    rules = load_rules()
    if rules is None:
        st.caption(tr("rules_missing"))
    else:
        st.caption(tr("rules", name=DEFAULT_SOURCES_PATH.name))

    manual: set[str] | None = None
    if selected is not None:
        manual = load_manual_models(selected / MANUAL_MODELS_FILE)

    tabs = st.tabs(
        [tr(key) for key in ("overview", "models", "quality", "proof", "evaluation", "compare")]
    )
    tab_overview, tab_models, tab_quality, tab_proof, tab_evaluation, tab_compare = tabs

    with tab_overview:
        if load_error:
            st.error(load_error)
        elif jobs:
            _render_overview(st, build_overview(jobs))
        elif not batches:
            st.caption(tr("pick_store"))

    with tab_models:
        if load_error:
            st.error(load_error)
        elif jobs and selected is not None:
            rows = build_model_rows(jobs, rules, folder=selected, manual_ids=manual)
            _render_models(st, rows, manual=manual)
        elif batches:
            st.info(tr("pick_store"))

    with tab_quality:
        if load_error:
            st.error(load_error)
        elif jobs:
            _render_quality(st, jobs)
        elif batches:
            st.info(tr("pick_store"))

    with tab_proof:
        if load_error:
            st.error(load_error)
        elif jobs and selected is not None:
            _render_proof(st, jobs, selected)
        elif batches:
            st.info(tr("pick_store"))

    with tab_evaluation:
        _render_evaluation(st, eval_folders)

    with tab_compare:
        _render_compare(st, batches, eval_folders)


if __name__ == "__main__":
    main()
