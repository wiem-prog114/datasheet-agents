"""Minimal Streamlit UI for datasheet extraction, validation, and evaluation reports.

Run with:
    streamlit run ui/app.py
"""

from __future__ import annotations

import csv
import io
import shutil
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from adapters.gemini_llm import GeminiLLMProvider, LLMCallError, LLMConfigError
from adapters.ocr_tesseract import TesseractOCRProvider, parse_ocr_languages
from adapters.pdf_reader import PDFReadError, PyMuPDFReader
from adapters.profile_loader import DEFAULT_PROFILE, ProfileError, list_profiles, load_profile
from adapters.schema_loader import SchemaError
from adapters.validation_rules_loader import ValidationRulesError
from agents.extraction import DEFAULT_MAX_CHARS, DEFAULT_MAX_PAGES, ExtractionAgent
from agents.validation import ValidationAgent, ValidationOutput
from config.settings import Settings
from domain.models import CleanedModel, ExtractionResult, Severity, ValidationIssue
from domain.naming import safe_token
from ports.llm import LLMProvider
from ports.ocr import OCRProvider
from ports.pdf_reader import PDFReader

ACCENT_COLOR = "#1D4ED8"
STATUS_LABELS = {
    "OK": "OK",
    Severity.WARNING.value: "Avertissement",
    Severity.ERROR.value: "Erreur",
}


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
    if isinstance(exc, PDFReadError):
        return f"Impossible de lire le fichier PDF : {msg}"
    if isinstance(exc, (ProfileError, SchemaError, ValidationRulesError)):
        return f"Profil ou schéma invalide : {msg}"
    return f"Erreur : {msg}"


def _inject_minimal_style() -> None:
    import streamlit as st

    st.markdown(
        f"""
        <style>
        .stApp {{ background-color: #FFFFFF; color: #1F2937; }}
        div.stButton > button[kind="primary"] {{
            background-color: {ACCENT_COLOR};
            border-color: {ACCENT_COLOR};
        }}
        .meta-banner {{
            background-color: #F8FAFC;
            border: 1px solid #CBD5E1;
            border-left: 4px solid {ACCENT_COLOR};
            border-radius: 4px;
            padding: 0.75rem 1rem;
            margin-bottom: 1rem;
            font-size: 0.92rem;
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def main() -> None:
    import streamlit as st

    st.set_page_config(
        page_title="Extraction de datasheets",
        layout="wide",
    )
    _inject_minimal_style()

    st.title("Extraction et validation de datasheets")
    st.caption("Architecture multi-agents — lecture PDF, OCR, extraction LLM et vérification")

    tab_extract, tab_eval = st.tabs(["Extraction PDF", "Rapports d'évaluation"])

    with tab_extract:
        st.info(
            "La recherche web automatique n'est pas incluse dans cette interface : "
            "importez directement la fiche technique au format PDF."
        )

        profiles = list_profiles() or [DEFAULT_PROFILE]
        with st.form("extraction_form"):
            uploaded = st.file_uploader("Fichier PDF de la datasheet", type=["pdf"])
            col1, col2, col3 = st.columns([2, 2, 1.5])
            manufacturer = col1.text_input("Fabricant", placeholder="ex. Fronius")
            model = col2.text_input("Modèle exact", placeholder="ex. Primo GEN24 5.0")
            profile = col3.selectbox("Profil produit", options=profiles, index=0)

            col4, col5 = st.columns(2)
            power_raw = col4.text_input(
                "Puissance AC attendue en W (optionnel)",
                placeholder="ex. 5000",
            )
            ocr_lang = col5.text_input("Langue(s) OCR Tesseract", value="eng")

            submitted = st.form_submit_button("Lancer l'extraction", type="primary")

        if submitted:
            if uploaded is None:
                st.error("Veuillez téléverser un fichier PDF.")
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
                        pages_str = ", ".join(str(p) for p in output.selected_pages)
                        st.markdown(
                            f'<div class="meta-banner">'
                            f"<strong>Modèle :</strong> {manufacturer.strip()} {model.strip()} "
                            f"({ext.model_id}) &nbsp;|&nbsp; "
                            f"<strong>Pages envoyées :</strong> {pages_str} "
                            f"({len(output.selected_pages)}/{output.total_pages})<br>"
                            f"<strong>LLM :</strong> {ext.llm_model} &nbsp;|&nbsp; "
                            f"<strong>Tokens :</strong> entrée={ext.tokens_in}, "
                            f"sortie={ext.tokens_out} &nbsp;|&nbsp; "
                            f"<strong>Latence :</strong> {ext.latency_s:.2f} s"
                            f"</div>",
                            unsafe_allow_html=True,
                        )

                        for warn in output.ocr_warnings:
                            st.warning(f"OCR : {warn}")
                        if output.page_selection_note:
                            st.warning(f"Sélection de pages : {output.page_selection_note}")
                        for issue in output.validation.issues:
                            if issue.field is None:
                                if issue.severity is Severity.ERROR:
                                    st.error(f"Document : {issue.reason}")
                                else:
                                    st.warning(f"Document : {issue.reason}")

                        rows = build_results_rows(output.field_names, output.validation)
                        st.dataframe(rows, use_container_width=True, hide_index=True)

                        metadata = {
                            "Fabricant": manufacturer.strip(),
                            "Modèle": model.strip(),
                            "Profil": profile,
                            "Fichier": safe_name,
                            "Pages envoyées": (
                                f"{pages_str} ({len(output.selected_pages)}/{output.total_pages})"
                            ),
                            "LLM": ext.llm_model,
                            "Tokens entrée": str(ext.tokens_in),
                            "Tokens sortie": str(ext.tokens_out),
                            "Latence (s)": f"{ext.latency_s:.2f}",
                        }
                        dl_col1, dl_col2 = st.columns(2)
                        base_name = ext.model_id
                        dl_col1.download_button(
                            "Télécharger en CSV",
                            data=export_csv_bytes(rows),
                            file_name=f"{base_name}_extraction.csv",
                            mime="text/csv",
                        )
                        dl_col2.download_button(
                            "Télécharger en Excel (.xlsx)",
                            data=export_excel_bytes(rows, metadata),
                            file_name=f"{base_name}_extraction.xlsx",
                            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        )
                    finally:
                        shutil.rmtree(tmp_dir, ignore_errors=True)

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


if __name__ == "__main__":
    main()
