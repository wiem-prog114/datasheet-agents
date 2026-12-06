"""Minimal Streamlit UI for datasheet extraction, validation, and evaluation reports.

Run with:
    streamlit run ui/app.py
"""

from __future__ import annotations

import csv
import html
import io
import re
import shutil
import tempfile
import uuid
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import typer
from dotenv import load_dotenv
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from adapters.csv_exporter import CsvExporter
from adapters.csv_input import InputConfig, read_models
from adapters.excel_exporter import ExcelExporter
from adapters.gemini_llm import GeminiLLMProvider, LLMCallError, LLMConfigError
from adapters.ocr_tesseract import TesseractOCRProvider, parse_ocr_languages
from adapters.pdf_reader import PDFReadError, PyMuPDFReader
from adapters.profile_loader import DEFAULT_PROFILE, ProfileError, list_profiles, load_profile
from adapters.schema_loader import SchemaError
from adapters.sources_loader import SourcesError, load_sources
from adapters.sqlite_job_store import SQLiteJobStore
from adapters.tavily_search import SearchCallError, SearchConfigError
from adapters.validation_rules_loader import ValidationRulesError
from agents.cleaning import CleaningAgent
from agents.download import DownloadAgent
from agents.extraction import DEFAULT_MAX_CHARS, DEFAULT_MAX_PAGES, ExtractionAgent
from agents.search import SearchAgent
from agents.validation import ValidationAgent, ValidationOutput
from config import DEFAULT_INPUT_CONFIG_PATH
from config.settings import Settings
from domain.models import CleanedModel, ExtractionResult, Severity, ValidationIssue
from domain.naming import safe_token
from orchestrator.cli import (
    DEFAULT_SAMPLES,
    _build_llm,
    _settings,
    build_downloader,
    build_search,
)
from orchestrator.pipeline import (
    RESULTS_COLUMNS,
    SUMMARY_COLUMNS,
    AcquisitionPipeline,
    acquisition_rows,
    result_rows,
    summary_rows,
)
from orchestrator.understanding import build_understanding
from ports.downloader import Downloader
from ports.llm import LLMProvider
from ports.ocr import OCRProvider
from ports.pdf_reader import PDFReader
from ports.search import SearchProvider

STATUS_LABELS = {
    "OK": "OK",
    Severity.WARNING.value: "Avertissement",
    Severity.ERROR.value: "Erreur",
}

# ---------------------------------------------------------------------------
# French translation of validation-reason strings produced by ValidationAgent.
# Applied in the UI only; never modifies agent code.
# ---------------------------------------------------------------------------
_REASON_TRANSLATIONS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"target model tokens not found in PDF: (.+)"),
        r"Tokens du modèle cible introuvables dans le PDF : \1",
    ),
    (
        re.compile(r"field '(.+)' is not in the extraction schema"),
        r"Champ « \1 » absent du schéma d'extraction",
    ),
    (
        re.compile(r"snippet not found on page (\d+)"),
        r"Citation introuvable à la page \1",
    ),
    (
        re.compile(r"no page text available for snippet verification"),
        "Texte de page indisponible pour vérifier la citation",
    ),
    (
        re.compile(r"no snippet provided; value cannot be verified"),
        "Aucune citation fournie ; valeur non vérifiable",
    ),
    (
        re.compile(
            r"cannot convert unit (.+?) to (.+?) for CSV crosscheck"
        ),
        r"Impossible de convertir l'unité \1 en \2 pour le recoupement CSV",
    ),
    (
        re.compile(
            r"extracted (\S+) ([\d.]+) (\S+) differs from CSV ([\d.]+) \3"
            r" beyond ([\d.%]+) tolerance"
        ),
        r"Champ \1 extrait : \2 \3 — CSV : \4 \3 (tolérance \5 dépassée)",
    ),
    (
        re.compile(r"extracted from OCR page (\d+); manual review needed"),
        r"Extrait par OCR (page \1) — vérification manuelle recommandée",
    ),
    (
        re.compile(
            r"value ([\d.]+) (\S*) is outside plausible range \[(.+?), (.+?)\]"
        ),
        r"Valeur \1 \2 hors de la plage plausible [\3, \4]",
    ),
    (
        re.compile(
            r"quoted row has different values across columns;"
            r" manual review needed to confirm model column"
        ),
        "La ligne citée présente plusieurs valeurs selon les colonnes — "
        "vérifier la colonne du modèle cible",
    ),
    (
        re.compile(
            r"source lists multiple slash-separated values \(e\.g\. .+?\);"
            r" manual review needed"
        ),
        "Source avec valeurs multiples séparées par « / » — "
        "vérification manuelle requise",
    ),
    (
        re.compile(
            r"quote contains family/ceiling phrasing \((.+?)\);"
            r" verify value applies to target model"
        ),
        r"La citation contient un terme de gamme/famille (\1) — "
        "vérifier que la valeur concerne bien ce modèle",
    ),
]


def _translate_reason(reason: str) -> str:
    """Return a French translation of a validation reason string.

    Falls back to the original string when no pattern matches.
    """
    for pattern, replacement in _REASON_TRANSLATIONS:
        translated = pattern.sub(replacement, reason)
        if translated != reason:
            return translated
    return reason


@dataclass(frozen=True)
class RunOutput:
    """Result bundle returned by :func:`run_single_pdf`."""

    extraction: ExtractionResult
    validation: ValidationOutput
    field_names: list[str]
    selected_pages: list[int]
    total_pages: int
    ocr_warnings: list[str]
    page_selection_note: str | None


def run_single_pdf(
    pdf_path: Path,
    manufacturer: str,
    model: str,
    *,
    profile: str = DEFAULT_PROFILE,
    power_w: float | None = None,
    ocr_lang: str = "eng",
    max_pages: int = DEFAULT_MAX_PAGES,
    max_chars: int = DEFAULT_MAX_CHARS,
    llm: LLMProvider | None = None,
    reader: PDFReader | None = None,
    ocr: OCRProvider | None = None,
) -> RunOutput:
    """Run PDF reading, OCR fallback, extraction, and validation on one PDF."""
    mfr = manufacturer.strip()
    mdl = model.strip()
    if not mfr or not mdl:
        raise ValueError("Le fabricant et le modèle doivent être renseignés.")

    schema, rules = load_profile(profile)
    if llm is None:
        load_dotenv(override=False)
        settings = Settings.from_env()
        llm = GeminiLLMProvider.from_settings(settings)
    if reader is None:
        reader = PyMuPDFReader()
    if ocr is None:
        tesseract = TesseractOCRProvider()
        ocr = tesseract if tesseract.is_available() else None

    ocr_langs = parse_ocr_languages(ocr_lang)
    cleaned = CleanedModel(
        model_id=f"{safe_token(mfr).lower()}__{safe_token(mdl).lower()}",
        manufacturer=mfr,
        model=mdl,
        ac_power_w=power_w,
        source_row=1,
    )
    multi_value_fields = {name for name, r in rules.ranges.items() if r.allow_slash_values}
    extractor = ExtractionAgent(
        reader,
        llm,
        schema,
        ocr=ocr,
        ocr_languages=ocr_langs,
        max_pages=max_pages,
        max_chars=max_chars,
        multi_value_fields=multi_value_fields,
    )
    pages = extractor.prepare_pages(pdf_path)
    extraction = extractor.run(cleaned, pdf_path, pages=pages)
    validation = ValidationAgent(schema, rules).run(extraction, cleaned, pages)

    return RunOutput(
        extraction=extraction,
        validation=validation,
        field_names=list(schema.field_names),
        selected_pages=list(extractor.last_selected_pages),
        total_pages=extractor.last_total_pages,
        ocr_warnings=list(extractor.last_ocr_warnings),
        page_selection_note=extractor.last_page_selection_note,
    )


@dataclass(frozen=True)
class FullChainOutput:
    """Result bundle returned by :func:`run_full_chain`."""

    data_dir: Path
    results_csv_path: Path
    results_excel_path: Path
    results_rows: list[dict[str, str]]
    status_rows: list[dict[str, str]]
    csv_bytes: bytes
    excel_bytes: bytes
    rejected_rows: list[dict[str, str]]
    cleaning_warnings: list[str]


def _read_semicolon_csv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return [dict(row) for row in csv.DictReader(fh, delimiter=";")]


def run_full_chain(
    input_csv: Path,
    *,
    profile: str = DEFAULT_PROFILE,
    limit: int = 3,
    data_dir: Path | None = None,
    input_config_path: Path = DEFAULT_INPUT_CONFIG_PATH,
    samples_dir: Path = DEFAULT_SAMPLES,
    search: SearchProvider | None = None,
    downloader: Downloader | None = None,
    llm: LLMProvider | None = None,
) -> FullChainOutput:
    """Run the full acquisition + understanding pipeline on an input CSV.

    Reuses ``_settings``, ``build_search``, ``build_downloader``, ``_build_llm``
    from ``orchestrator.cli`` and ``build_understanding`` from
    ``orchestrator.understanding``. The ``AcquisitionPipeline`` and exporter
    wiring itself lives inside the Typer ``run`` command in
    ``orchestrator/cli.py`` (no standalone helper exists), so that wiring is
    replicated here with injectable ports for offline tests.
    """
    run_dir = data_dir if data_dir is not None else Path("data") / "ui_runs" / uuid.uuid4().hex[:10]
    run_dir.mkdir(parents=True, exist_ok=True)

    settings = _settings(run_dir)
    sources = load_sources(settings.sources_path)
    records = read_models(input_csv, InputConfig.load(input_config_path))

    search_provider = search if search is not None else build_search(settings, samples_dir)
    downloader_impl = (
        downloader if downloader is not None else build_downloader("auto", settings, samples_dir)
    )
    llm_provider = llm if llm is not None else _build_llm(settings)
    understanding = build_understanding(llm_provider, profile=profile)

    store = SQLiteJobStore(settings.db_path)
    try:
        pipeline = AcquisitionPipeline(
            store,
            CleaningAgent(),
            SearchAgent(search_provider, sources=sources),
            DownloadAgent(downloader_impl, settings.pdf_dir, sources=sources),
            extractor=understanding.extractor,
            validator=understanding.validator,
        )
        cleaned = pipeline.ingest(records, limit=limit)
        pipeline.run(only=[m.model_id for m in cleaned.models])

        jobs = store.list_jobs()
        CsvExporter().export(acquisition_rows(jobs), settings.data_dir / "acquisition.csv")
        rows = result_rows(jobs)
        results_csv_path = CsvExporter().export(rows, settings.data_dir / "results.csv")
        results_excel_path = ExcelExporter().export(
            rows,
            settings.data_dir / "results.xlsx",
            columns=RESULTS_COLUMNS,
            summary_rows=summary_rows(jobs),
            summary_columns=SUMMARY_COLUMNS,
        )

        status_rows = [
            {
                "model_id": job.model_id,
                "Fabricant": job.manufacturer,
                "Modèle": job.model,
                "Statut": job.status.value,
                "Raison / Détail": job.last_error or str(job.data.get("pdf_path") or ""),
            }
            for job in jobs
        ]
        rejected_rows = [
            {
                "Ligne": str(r.row_number),
                "Fabricant": r.manufacturer,
                "Modèle": r.model,
                "Motif": r.reason,
            }
            for r in cleaned.rejected
        ]
    finally:
        store.close()

    return FullChainOutput(
        data_dir=settings.data_dir,
        results_csv_path=results_csv_path,
        results_excel_path=results_excel_path,
        results_rows=_read_semicolon_csv(results_csv_path),
        status_rows=status_rows,
        csv_bytes=results_csv_path.read_bytes(),
        excel_bytes=results_excel_path.read_bytes(),
        rejected_rows=rejected_rows,
        cleaning_warnings=list(cleaned.warnings),
    )


def build_results_rows(
    field_names: list[str], validation: ValidationOutput
) -> list[dict[str, str]]:
    """Format extracted values and validation issues into display/export rows."""
    by_field: dict[str, list[ValidationIssue]] = defaultdict(list)
    for issue in validation.issues:
        if issue.field is not None:
            by_field[issue.field].append(issue)

    rows: list[dict[str, str]] = []
    for field_name in field_names:
        ev = validation.result.values[field_name]
        issues = by_field.get(field_name, [])
        if any(i.severity is Severity.ERROR for i in issues):
            status = STATUS_LABELS[Severity.ERROR.value]
        elif issues:
            status = STATUS_LABELS[Severity.WARNING.value]
        else:
            status = STATUS_LABELS["OK"]

        rows.append(
            {
                "Champ": field_name,
                "Valeur": "NA" if ev.is_na else str(ev.value),
                "Unité": "" if ev.is_na or not ev.unit else ev.unit,
                "Page": "" if ev.is_na or ev.page is None else str(ev.page),
                "Citation": "" if ev.is_na or not ev.snippet else ev.snippet,
                "Statut": status,
                "Raison": "; ".join(i.reason for i in issues),
            }
        )
    return rows


def export_csv_bytes(rows: list[dict[str, str]]) -> bytes:
    """Serialize result rows to semicolon-delimited UTF-8 CSV with BOM."""
    buf = io.StringIO()
    fieldnames = ["Champ", "Valeur", "Unité", "Page", "Citation", "Statut", "Raison"]
    writer = csv.DictWriter(buf, fieldnames=fieldnames, delimiter=";", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8-sig")


def export_excel_bytes(
    rows: list[dict[str, str]], metadata: dict[str, str] | None = None
) -> bytes:
    """Serialize result rows and optional metadata into an Excel workbook."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Résultats"

    headers = ["Champ", "Valeur", "Unité", "Page", "Citation", "Statut", "Raison"]
    ws.append(headers)
    header_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
    header_font = Font(bold=True, color="1F2937")
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font

    for row in rows:
        ws.append([row.get(h, "") for h in headers])

    for col in ws.columns:
        max_len = max(len(str(c.value or "")) for c in col)
        ws.column_dimensions[col[0].column_letter].width = min(max(max_len + 3, 12), 55)

    if metadata:
        meta_ws = wb.create_sheet("Métadonnées")
        meta_ws.append(["Paramètre", "Valeur"])
        for k, v in metadata.items():
            meta_ws.append([k, v])
        meta_ws.column_dimensions["A"].width = 24
        meta_ws.column_dimensions["B"].width = 50

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _read_eval_csv(path: Path) -> list[dict[str, str]]:
    for delim in (";", ","):
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh, delimiter=delim)
            if reader.fieldnames and len(reader.fieldnames) > 1:
                return [dict(r) for r in reader]
    return []


def load_eval_reports(data_dir: Path = Path("data")) -> dict[str, dict[str, Any]]:
    """Discover evaluation report folders under ``data_dir``."""
    if not data_dir.is_dir():
        return {}
    reports: dict[str, dict[str, Any]] = {}
    for sub in sorted(p for p in data_dir.iterdir() if p.is_dir()):
        md_path = sub / "eval_report.md"
        csv_files = sorted(sub.glob("eval_*.csv"))
        if not md_path.exists() and not csv_files:
            continue
        reports[sub.name] = {
            "markdown": md_path.read_text(encoding="utf-8") if md_path.exists() else None,
            "tables": {f.name: _read_eval_csv(f) for f in csv_files},
        }
    return reports


def format_error_message(exc: Exception) -> str:
    """Return a clear French user-facing error message without leaking secrets."""
    msg = str(exc)
    if isinstance(exc, LLMConfigError):
        return (
            "Configuration LLM manquante ou invalide : vérifiez la variable "
            "d'environnement requise dans .env (non affichée par sécurité)."
        )
    if isinstance(exc, SearchConfigError):
        return (
            "Configuration de recherche web manquante ou invalide : vérifiez "
            "SEARCH_PROVIDER et SEARCH_API_KEY dans .env (non affichée par sécurité)."
        )
    if isinstance(exc, typer.BadParameter):
        low = msg.lower()
        if "search_api_key" in low or "search_provider" in low:
            return (
                "Configuration de recherche web manquante ou invalide : vérifiez "
                "SEARCH_PROVIDER et SEARCH_API_KEY dans .env (non affichée par sécurité)."
            )
        if "llm_api_key" in low or "gemini" in low:
            return (
                "Configuration LLM manquante ou invalide : vérifiez LLM_PROVIDER, "
                "LLM_MODEL et LLM_API_KEY dans .env (non affichée par sécurité)."
            )
        return f"Paramètre invalide : {msg}"
    if isinstance(exc, SearchCallError):
        low = msg.lower()
        if "401" in low or "403" in low or "unauthorized" in low or "api key" in low:
            return (
                "Clé API de recherche refusée ou invalide : vérifiez SEARCH_API_KEY "
                "dans .env (non affichée par sécurité)."
            )
        if "429" in low or "quota" in low or "rate" in low:
            return (
                "Limite de requêtes de l'API de recherche atteinte (erreur 429). "
                "Patientez avant de relancer."
            )
        return f"Échec de la recherche web : {msg}"
    if isinstance(exc, LLMCallError):
        low = msg.lower()
        if "503" in low or "unavailable" in low or "high demand" in low:
            return (
                "Le service Gemini est temporairement indisponible (erreur 503). "
                "Veuillez réessayer dans quelques instants."
            )
        if "429" in low or "quota" in low or "rate" in low:
            return (
                "Limite de requêtes ou quota Gemini atteint (erreur 429). "
                "Patientez avant de relancer."
            )
        return f"Échec de l'appel au modèle de langage : {msg}"
    if isinstance(exc, (httpx.HTTPError, ConnectionError, TimeoutError)):
        return (
            "Erreur réseau lors de la recherche ou du téléchargement : "
            "vérifiez votre connexion internet et réessayez."
        )
    if isinstance(exc, SourcesError):
        return f"Configuration des sources invalide : {msg}"
    if isinstance(exc, PDFReadError):
        return f"Impossible de lire le fichier PDF : {msg}"
    if isinstance(exc, (ProfileError, SchemaError, ValidationRulesError)):
        return f"Profil ou schéma invalide : {msg}"
    return f"Erreur : {msg}"


def _inject_minimal_style() -> None:
    import streamlit as st

    st.markdown(
        """
        <style>
        #MainMenu, footer, [data-testid="stDeployButton"] { visibility: hidden; }
        header[data-testid="stHeader"] { background: transparent; }

        .stApp {
            background-color: #0B1120;
            color: #F1F5F9;
            font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
        }
        section[data-testid="stSidebar"] {
            background-color: #0F172A;
            border-right: 1px solid rgba(148, 163, 184, 0.14);
        }
        .block-container {
            padding-top: 2rem;
            padding-bottom: 3rem;
            max-width: 1200px;
        }

        /* Gradient primary button (indigo -> cyan) */
        div.stButton > button[kind="primary"],
        div[data-testid="stFormSubmitButton"] > button {
            background: linear-gradient(135deg, #6366F1 0%, #06B6D4 100%);
            border: none;
            color: #FFFFFF;
            font-weight: 600;
            border-radius: 10px;
            padding: 0.6rem 1.2rem;
            width: 100%;
            transition: opacity 0.15s ease;
        }
        div.stButton > button[kind="primary"]:hover,
        div[data-testid="stFormSubmitButton"] > button:hover {
            opacity: 0.92;
            color: #FFFFFF;
        }

        /* Hero header */
        .hero-card {
            background: linear-gradient(145deg, #111827 0%, #0F172A 100%);
            border: 1px solid rgba(148, 163, 184, 0.18);
            border-radius: 14px;
            padding: 1.6rem 1.8rem;
            margin-bottom: 1.5rem;
        }
        .hero-title {
            font-size: 1.85rem;
            font-weight: 700;
            letter-spacing: -0.02em;
            margin: 0 0 0.35rem 0;
            background: linear-gradient(90deg, #F8FAFC 0%, #93C5FD 60%, #22D3EE 100%);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
        }
        .hero-sub {
            color: #94A3B8;
            font-size: 1rem;
            margin: 0 0 1.1rem 0;
        }
        .pipeline-steps {
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: 0.5rem;
        }
        .step-pill {
            background: rgba(99, 102, 241, 0.14);
            border: 1px solid rgba(99, 102, 241, 0.35);
            color: #E2E8F0;
            padding: 0.32rem 0.85rem;
            border-radius: 999px;
            font-size: 0.88rem;
            font-weight: 600;
        }
        .step-sep {
            color: #06B6D4;
            font-weight: 700;
            font-size: 0.95rem;
        }

        /* KPI summary cards */
        .kpi-grid {
            display: grid;
            grid-template-columns: repeat(5, minmax(0, 1fr));
            gap: 0.9rem;
            margin: 0.8rem 0 1.2rem 0;
        }
        .kpi-card {
            background-color: #111827;
            border: 1px solid rgba(148, 163, 184, 0.16);
            border-radius: 12px;
            padding: 1rem 1.1rem;
        }
        .kpi-label {
            color: #94A3B8;
            font-size: 0.82rem;
            text-transform: uppercase;
            letter-spacing: 0.04em;
            margin-bottom: 0.35rem;
        }
        .kpi-value {
            color: #F8FAFC;
            font-size: 1.55rem;
            font-weight: 700;
            line-height: 1.2;
        }
        .kpi-ok { color: #34D399; }
        .kpi-warn { color: #FBBF24; }
        .kpi-err { color: #F87171; }

        /* Run metadata banner */
        .meta-banner {
            background-color: #111827;
            border: 1px solid rgba(148, 163, 184, 0.16);
            border-left: 4px solid #6366F1;
            border-radius: 10px;
            padding: 0.9rem 1.15rem;
            margin-bottom: 1.2rem;
            color: #CBD5E1;
            font-size: 0.94rem;
            line-height: 1.6;
        }

        /* Results table card */
        .table-card {
            background-color: #111827;
            border: 1px solid rgba(148, 163, 184, 0.16);
            border-radius: 12px;
            overflow-x: auto;
            margin-bottom: 1.2rem;
        }
        .res-table {
            width: 100%;
            border-collapse: collapse;
            font-size: 0.94rem;
        }
        .res-table th {
            text-align: left;
            padding: 0.85rem 1rem;
            background-color: #0F172A;
            color: #94A3B8;
            font-weight: 600;
            font-size: 0.82rem;
            text-transform: uppercase;
            letter-spacing: 0.04em;
            border-bottom: 1px solid rgba(148, 163, 184, 0.18);
        }
        .res-table td {
            padding: 0.85rem 1rem;
            border-bottom: 1px solid rgba(148, 163, 184, 0.10);
            vertical-align: top;
            color: #F1F5F9;
        }
        .res-table tr:last-child td { border-bottom: none; }
        .field-name { font-weight: 600; color: #E2E8F0; white-space: nowrap; }
        .val-na { color: #64748B; font-style: italic; font-weight: 500; }
        .val-ok { font-weight: 600; color: #F8FAFC; }
        .unit-tag { color: #94A3B8; font-size: 0.88rem; margin-left: 0.25rem; }
        .page-pill {
            display: inline-block;
            background: rgba(6, 182, 212, 0.14);
            color: #67E8F9;
            border: 1px solid rgba(6, 182, 212, 0.30);
            border-radius: 6px;
            padding: 0.12rem 0.45rem;
            font-size: 0.8rem;
            font-weight: 600;
            white-space: nowrap;
        }
        .quote-text {
            color: #CBD5E1;
            font-size: 0.86rem;
            font-style: italic;
            line-height: 1.45;
        }
        .badge {
            display: inline-block;
            padding: 0.22rem 0.65rem;
            border-radius: 999px;
            font-size: 0.8rem;
            font-weight: 600;
            white-space: nowrap;
        }
        .badge-ok {
            background: rgba(16, 185, 129, 0.16);
            color: #34D399;
            border: 1px solid rgba(16, 185, 129, 0.35);
        }
        .badge-na {
            background: rgba(100, 116, 139, 0.16);
            color: #94A3B8;
            border: 1px solid rgba(100, 116, 139, 0.30);
        }
        .badge-warn {
            background: rgba(245, 158, 11, 0.16);
            color: #FBBF24;
            border: 1px solid rgba(245, 158, 11, 0.35);
        }
        .badge-err {
            background: rgba(239, 68, 68, 0.16);
            color: #F87171;
            border: 1px solid rgba(239, 68, 68, 0.35);
        }
        .reason-text { color: #CBD5E1; font-size: 0.88rem; }
        .empty-state {
            background-color: #111827;
            border: 1px dashed rgba(148, 163, 184, 0.28);
            border-radius: 12px;
            padding: 2.5rem 1.5rem;
            text-align: center;
            color: #94A3B8;
            font-size: 1rem;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _render_hero() -> None:
    import streamlit as st

    st.markdown(
        """
        <div class="hero-card">
          <div class="hero-title">Extraction &amp; validation de datasheets</div>
          <p class="hero-sub">
            Analyse multi-agents de fiches techniques PDF
            avec citations vérifiées et contrôle par profil.
          </p>
          <div class="pipeline-steps">
            <span class="step-pill">PDF</span>
            <span class="step-sep">&gt;</span>
            <span class="step-pill">Lecture</span>
            <span class="step-sep">&gt;</span>
            <span class="step-pill">Extraction</span>
            <span class="step-sep">&gt;</span>
            <span class="step-pill">Validation</span>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_summary_cards(
    rows: list[dict[str, str]], selected_count: int, total_pages: int
) -> None:
    import streamlit as st

    total_fields = len(rows)
    found_count = sum(1 for r in rows if r["Valeur"] != "NA")
    ok_count = sum(1 for r in rows if r["Statut"] == "OK")
    warn_count = sum(1 for r in rows if r["Statut"] == "Avertissement")
    err_count = sum(1 for r in rows if r["Statut"] == "Erreur")

    st.markdown(
        f"""
        <div class="kpi-grid">
          <div class="kpi-card">
            <div class="kpi-label">Champs trouvés</div>
            <div class="kpi-value">{found_count} / {total_fields}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">OK</div>
            <div class="kpi-value kpi-ok">{ok_count}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Avertissements</div>
            <div class="kpi-value kpi-warn">{warn_count}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Erreurs</div>
            <div class="kpi-value kpi-err">{err_count}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Pages envoyées</div>
            <div class="kpi-value">{selected_count} / {total_pages}</div>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_results_table(rows: list[dict[str, str]]) -> None:
    import streamlit as st

    body_parts: list[str] = []
    for row in rows:
        field_esc = html.escape(row["Champ"])
        is_na = row["Valeur"] == "NA"
        val_esc = html.escape(row["Valeur"])
        unit_esc = html.escape(row["Unité"])
        page_esc = html.escape(row["Page"])
        quote_esc = html.escape(row["Citation"])
        status_raw = row["Statut"]
        status_esc = html.escape(status_raw)
        reason_raw = row["Raison"]
        reason_fr = _translate_reason(reason_raw) if reason_raw else ""
        reason_esc = html.escape(reason_fr)

        if is_na:
            val_html = '<span class="val-na">NA</span>'
        else:
            unit_html = f'<span class="unit-tag">{unit_esc}</span>' if unit_esc else ""
            val_html = f'<span class="val-ok">{val_esc}</span>{unit_html}'

        page_html = f'<span class="page-pill">p. {page_esc}</span>' if page_esc else "—"
        quote_html = f'<span class="quote-text">« {quote_esc} »</span>' if quote_esc else "—"

        if is_na:
            badge_cls = "badge-na"
            badge_label = "Non trouvé"
        elif status_raw == "OK":
            badge_cls = "badge-ok"
            badge_label = status_esc
        elif status_raw == "Avertissement":
            badge_cls = "badge-warn"
            badge_label = status_esc
        else:
            badge_cls = "badge-err"
            badge_label = status_esc

        reason_html = (
            f'<span class="reason-text">{reason_esc}</span>' if reason_esc else "—"
        )

        body_parts.append(
            f"<tr>"
            f'<td class="field-name">{field_esc}</td>'
            f"<td>{val_html}</td>"
            f"<td>{page_html}</td>"
            f"<td>{quote_html}</td>"
            f'<td><span class="badge {badge_cls}">{badge_label}</span></td>'
            f"<td>{reason_html}</td>"
            f"</tr>"
        )

    table_html = (
        '<div class="table-card"><table class="res-table">'
        "<thead><tr>"
        "<th>Champ</th><th>Valeur</th><th>Page</th>"
        "<th>Citation (preuve)</th><th>Statut</th><th>Raison</th>"
        "</tr></thead>"
        f"<tbody>{''.join(body_parts)}</tbody>"
        "</table></div>"
    )
    st.markdown(table_html, unsafe_allow_html=True)


def main() -> None:
    import streamlit as st

    st.set_page_config(
        page_title="Extraction de datasheets",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    _inject_minimal_style()
    _render_hero()

    profiles = list_profiles() or [DEFAULT_PROFILE]
    with st.sidebar:
        st.subheader("Paramètres d'analyse")
        st.info(
            "Analyse unitaire : importez directement un PDF local. "
            "Pour la recherche web et le traitement d'un CSV complet, "
            "utilisez l'onglet « Chaîne complète »."
        )
        with st.form("extraction_form"):
            uploaded = st.file_uploader("Fichier PDF de la datasheet", type=["pdf"])
            manufacturer = st.text_input("Fabricant", placeholder="ex. Fronius")
            model = st.text_input("Modèle exact", placeholder="ex. Primo GEN24 5.0")
            profile = st.selectbox("Profil produit", options=profiles, index=0)
            power_raw = st.text_input(
                "Puissance AC attendue en W (optionnel)",
                placeholder="ex. 5000",
            )
            ocr_lang = st.text_input("Langue(s) OCR Tesseract", value="eng")
            submitted = st.form_submit_button("Lancer l'extraction", type="primary")

    if submitted:
        if uploaded is None:
            st.error("Veuillez téléverser un fichier PDF dans la barre latérale.")
        elif not manufacturer.strip() or not model.strip():
            st.error("Veuillez renseigner le fabricant et le modèle.")
        else:
            power_w: float | None = None
            power_error = False
            if power_raw.strip():
                try:
                    power_w = float(power_raw.strip().replace(",", "."))
                    if power_w < 0:
                        raise ValueError
                except ValueError:
                    st.error("La puissance AC doit être un nombre positif en watts.")
                    power_error = True

            if not power_error:
                tmp_dir = Path(tempfile.mkdtemp(prefix="datasheet_ui_"))
                safe_name = Path(uploaded.name).name or "datasheet.pdf"
                tmp_pdf = tmp_dir / safe_name
                try:
                    tmp_pdf.write_bytes(uploaded.getbuffer())
                    with st.spinner("Lecture du PDF, extraction et validation en cours..."):
                        output = run_single_pdf(
                            tmp_pdf,
                            manufacturer,
                            model,
                            profile=profile,
                            power_w=power_w,
                            ocr_lang=ocr_lang.strip() or "eng",
                        )
                except Exception as exc:
                    st.error(format_error_message(exc))
                else:
                    ext = output.extraction
                    rows = build_results_rows(output.field_names, output.validation)
                    pages_str = ", ".join(str(p) for p in output.selected_pages)
                    doc_issues = [
                        (i.severity, i.reason)
                        for i in output.validation.issues
                        if i.field is None
                    ]
                    st.session_state["ui_result"] = {
                        "manufacturer": manufacturer.strip(),
                        "model": model.strip(),
                        "profile": profile,
                        "safe_name": safe_name,
                        "model_id": ext.model_id,
                        "pages_str": pages_str,
                        "selected_count": len(output.selected_pages),
                        "total_pages": output.total_pages,
                        "llm_model": ext.llm_model,
                        "tokens_in": ext.tokens_in,
                        "tokens_out": ext.tokens_out,
                        "latency_s": ext.latency_s,
                        "ocr_warnings": output.ocr_warnings,
                        "page_selection_note": output.page_selection_note,
                        "doc_issues": doc_issues,
                        "rows": rows,
                    }
                finally:
                    shutil.rmtree(tmp_dir, ignore_errors=True)

    tab_extract, tab_eval, tab_chain = st.tabs(
        ["Résultats d'extraction", "Rapports d'évaluation", "Chaîne complète"]
    )

    with tab_extract:
        res = st.session_state.get("ui_result")
        if not res:
            st.markdown(
                '<div class="empty-state">'
                "Téléversez un fichier PDF et renseignez le fabricant et le modèle "
                "dans la barre latérale pour lancer l'analyse."
                "</div>",
                unsafe_allow_html=True,
            )
        else:
            _render_summary_cards(res["rows"], res["selected_count"], res["total_pages"])

            mfr_esc = html.escape(res["manufacturer"])
            mdl_esc = html.escape(res["model"])
            id_esc = html.escape(res["model_id"])
            prof_esc = html.escape(res["profile"])
            pages_esc = html.escape(res["pages_str"])
            llm_esc = html.escape(res["llm_model"] or "—")

            st.markdown(
                f'<div class="meta-banner">'
                f"<strong>Modèle :</strong> {mfr_esc} {mdl_esc} (<code>{id_esc}</code>)"
                f" &nbsp;|&nbsp; <strong>Profil :</strong> {prof_esc}<br>"
                f"<strong>Pages envoyées :</strong> {pages_esc} "
                f"({res['selected_count']}/{res['total_pages']})"
                f" &nbsp;|&nbsp; <strong>LLM :</strong> {llm_esc}"
                f" &nbsp;|&nbsp; <strong>Tokens :</strong> entrée={res['tokens_in']}, "
                f"sortie={res['tokens_out']}"
                f" &nbsp;|&nbsp; <strong>Latence :</strong> {res['latency_s']:.2f} s"
                f"</div>",
                unsafe_allow_html=True,
            )

            for warn in res["ocr_warnings"]:
                st.warning(f"OCR : {warn}")
            if res["page_selection_note"]:
                st.warning(f"Sélection de pages : {res['page_selection_note']}")
            for sev, reason in res["doc_issues"]:
                if sev is Severity.ERROR:
                    st.error(f"Document : {reason}")
                else:
                    st.warning(f"Document : {reason}")

            _render_results_table(res["rows"])

            metadata = {
                "Fabricant": res["manufacturer"],
                "Modèle": res["model"],
                "Profil": res["profile"],
                "Fichier": res["safe_name"],
                "Pages envoyées": (
                    f"{res['pages_str']} ({res['selected_count']}/{res['total_pages']})"
                ),
                "LLM": res["llm_model"] or "",
                "Tokens entrée": str(res["tokens_in"]),
                "Tokens sortie": str(res["tokens_out"]),
                "Latence (s)": f"{res['latency_s']:.2f}",
            }
            dl_col1, dl_col2, _ = st.columns([1.2, 1.4, 2.4])
            dl_col1.download_button(
                "Télécharger en CSV",
                data=export_csv_bytes(res["rows"]),
                file_name=f"{res['model_id']}_extraction.csv",
                mime="text/csv",
            )
            dl_col2.download_button(
                "Télécharger en Excel (.xlsx)",
                data=export_excel_bytes(res["rows"], metadata),
                file_name=f"{res['model_id']}_extraction.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )

    with tab_eval:
        reports = load_eval_reports(Path("data"))
        if not reports:
            st.info("Aucun rapport d'évaluation trouvé dans le dossier data/.")
        else:
            selected = st.selectbox("Jeu d'évaluation", options=list(reports.keys()))
            report = reports[selected]
            if report["markdown"]:
                st.markdown(report["markdown"])
            for table_name, table_rows in report["tables"].items():
                st.subheader(table_name)
                if table_rows:
                    st.dataframe(table_rows, use_container_width=True, hide_index=True)
                else:
                    st.caption("Table vide.")

    with tab_chain:
        st.subheader("Chaîne complète (CSV → recherche → téléchargement → extraction → validation)")
        with st.form("full_chain_form"):
            chain_csv = st.file_uploader(
                "Fichier CSV d'entrée",
                type=["csv"],
                key="chain_csv",
            )
            col_prof, col_lim = st.columns([2, 1])
            chain_profile = col_prof.selectbox(
                "Profil produit",
                options=profiles,
                index=0,
                key="chain_profile",
            )
            chain_limit = col_lim.number_input(
                "Limite de modèles",
                min_value=1,
                max_value=10,
                value=3,
                step=1,
                key="chain_limit",
            )
            chain_submitted = st.form_submit_button(
                "Lancer la chaîne complète",
                type="primary",
            )

        if chain_submitted:
            if chain_csv is None:
                st.error("Veuillez téléverser un fichier CSV.")
            else:
                tmp_dir = Path(tempfile.mkdtemp(prefix="datasheet_chain_"))
                safe_csv_name = Path(chain_csv.name).name or "models.csv"
                tmp_csv = tmp_dir / safe_csv_name
                try:
                    tmp_csv.write_bytes(chain_csv.getbuffer())
                    with st.spinner(
                        "Exécution de la chaîne complète en cours "
                        "(recherche, téléchargement, extraction, validation)..."
                    ):
                        chain_out = run_full_chain(
                            tmp_csv,
                            profile=chain_profile,
                            limit=int(chain_limit),
                        )
                except Exception as exc:
                    st.error(format_error_message(exc))
                else:
                    st.session_state["chain_result"] = {
                        "csv_name": safe_csv_name,
                        "profile": chain_profile,
                        "limit": int(chain_limit),
                        "status_rows": chain_out.status_rows,
                        "results_rows": chain_out.results_rows,
                        "csv_bytes": chain_out.csv_bytes,
                        "excel_bytes": chain_out.excel_bytes,
                        "rejected_rows": chain_out.rejected_rows,
                        "cleaning_warnings": chain_out.cleaning_warnings,
                    }
                finally:
                    shutil.rmtree(tmp_dir, ignore_errors=True)

        chain_res = st.session_state.get("chain_result")
        if not chain_res:
            st.markdown(
                '<div class="empty-state">'
                "Téléversez un fichier CSV, choisissez un profil et une limite (1 à 10) "
                "puis lancez la chaîne complète."
                "</div>",
                unsafe_allow_html=True,
            )
        else:
            status_rows = chain_res["status_rows"]
            validated_count = sum(1 for r in status_rows if r["Statut"] == "VALIDATED")
            failed_count = sum(
                1 for r in status_rows if r["Statut"] in ("FAILED", "NOT_FOUND")
            )
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Modèles traités", len(status_rows))
            m2.metric("Validés", validated_count)
            m3.metric("Non trouvés / échoués", failed_count)
            m4.metric("Lignes dans results.csv", len(chain_res["results_rows"]))

            for warn in chain_res["cleaning_warnings"]:
                st.warning(f"Nettoyage : {warn}")
            if chain_res["rejected_rows"]:
                st.warning("Certaines lignes du CSV ont été ignorées lors du nettoyage.")
                st.dataframe(chain_res["rejected_rows"], width="stretch", hide_index=True)

            st.subheader("Statut par modèle")
            if status_rows:
                st.dataframe(status_rows, width="stretch", hide_index=True)
            else:
                st.info("Aucun modèle enregistré dans le job store.")

            st.subheader("Résultats extraits (results.csv)")
            if chain_res["results_rows"]:
                st.dataframe(chain_res["results_rows"], width="stretch", hide_index=True)
            else:
                st.info("Aucune valeur extraite dans results.csv.")

            dl1, dl2, _ = st.columns([1.2, 1.4, 2.4])
            dl1.download_button(
                "Télécharger results.csv",
                data=chain_res["csv_bytes"],
                file_name="results.csv",
                mime="text/csv",
                key="chain_dl_csv",
            )
            dl2.download_button(
                "Télécharger results.xlsx",
                data=chain_res["excel_bytes"],
                file_name="results.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key="chain_dl_xlsx",
            )


if __name__ == "__main__":
    main()
