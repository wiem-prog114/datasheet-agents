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
import re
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
    "OK": ("Citation vérifiée", "Verified quote"),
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
    "tokens": ("Jetons enregistrés", "Recorded tokens"),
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
    # --- presentation additions -------------------------------------------------
    "submitted": ("Modèles soumis", "Submitted models"),
    "validated_n": ("Validés", "Validated"),
    "non_na_values": ("Valeurs extraites (non NA)", "Extracted values (non-NA)"),
    "overall_coverage": ("Couverture globale", "Overall coverage"),
    "flagged_values": ("Valeurs signalées", "Flagged values"),
    "warning_records": ("Signalements de validation", "Validation warning records"),
    "error_issues": ("Problèmes ERROR", "ERROR issues"),
    "overview_notes": (
        "« Validé » signifie que l’étape de validation s’est terminée, pas que chaque valeur "
        "extraite est juste. Couverture = valeurs non NA / ({validated} modèles validés × "
        "champs). Valeurs signalées = couples modèle–champ distincts avec au moins un "
        "avertissement ; une valeur peut porter plusieurs signalements. Jetons enregistrés : "
        "une réponse servie par le cache conserve le nombre de jetons de l’appel d’origine ; "
        "ce total n’est donc pas la consommation réelle de l’API lors de cette exécution.",
        "“Validated” means the validation stage completed, not that every extracted value is "
        "correct. Coverage = non-NA values / ({validated} validated models × fields). Flagged "
        "values = distinct model–field pairs with at least one warning; one value can carry "
        "several warning records. Recorded tokens: a cached response keeps the token counts "
        "of its original call, so this total is not the fresh API usage of this run.",
    ),
    "acquisition": ("Acquisition des documents", "Document acquisition"),
    "auto_retained": ("Acquisition automatique retenue", "Automatic acquisition retained"),
    "manual_supplied": ("Fournis manuellement", "Supplied manually"),
    "not_acquired": ("Non acquis", "Not acquired"),
    "acquisition_notes": (
        "Automatique retenue : PDF obtenu par la recherche et le téléchargement automatiques, "
        "puis conservé. Cela ne prouve pas qu’il s’agit de la bonne fiche technique : "
        "l’identité des documents a été contrôlée à la main (pages de titre). Un domaine "
        "officiel ne garantit pas le bon document. Fournis manuellement : modèles listés dans "
        "manual_models.txt. La provenance des PDF réutilisés depuis le disque (fichiers "
        "issus d’essais antérieurs) n’est pas entièrement vérifiée. Provenance détaillée : "
        "docs/results/final2_analysis.md.",
        "Automatic retained: PDF obtained by automatic search and download, then kept. This "
        "does not prove it is the right datasheet: document identity was checked by hand "
        "(title pages). An official domain does not guarantee the right document. Supplied "
        "manually: models listed in manual_models.txt. The provenance of PDFs reused from "
        "disk (files from earlier trials) is not fully verified. Detailed provenance: "
        "docs/results/final2_analysis.md.",
    ),
    "document_caveats": ("Réserves sur l’identité des documents", "Document identity caveats"),
    "shared_pdf": ("PDF partagé (même SHA-256) : {models}", "Shared PDF (same SHA-256): {models}"),
    "no_caveats": ("Aucune réserve enregistrée.", "No caveat recorded."),
    "latency_table": ("Détail des latences", "Latency details"),
    "outdated": ("{name} (obsolète)", "{name} (outdated)"),
    "official_results": (
        "Résultats officiels du programme d’évaluation (stricts)",
        "Official strict evaluation-runner results",
    ),
    "official_caption": (
        "Sortie de eval/runner.py sans modification ({name}). Précision {p} · Rappel {r} · "
        "Exactitude des NA {n} · Pages {pg}.",
        "eval/runner.py output, unchanged ({name}). Precision {p} · Recall {r} · "
        "NA correctness {n} · Pages {pg}.",
    ),
    "supplementary": (
        "Calculs complémentaires (manuels, hors programme d’évaluation)",
        "Supplementary manual calculations (not runner output)",
    ),
    "supplementary_caption": (
        "Calculés à la main à partir des comptages du programme ; décisions documentées dans "
        "{source}. Ils ne remplacent pas les résultats officiels.",
        "Hand-calculated from the runner counts; decisions documented in {source}. They do not "
        "replace the official results.",
    ),
    "calc": ("Calcul", "Calculation"),
    "strict_excluded": (
        "Strict, cellules ambiguës exclues",
        "Strict, ambiguous cells excluded",
    ),
    "semantic_excluded": (
        "Correspondance sémantique, cellules ambiguës exclues",
        "Semantic matching, ambiguous cells excluded",
    ),
    "accepted_title": (
        "Formulations d’architecture acceptées ({count})",
        "Accepted architecture formulations ({count})",
    ),
    "remaining_errors": (
        "Restent comptés comme erreurs : {mismatches} valeur(s) fausse(s) non reclassée(s) "
        "et {fp} faux positif(s) hors cellules ambiguës.",
        "Still counted as errors: {mismatches} wrong value(s) not reclassified and {fp} "
        "false positive(s) outside the ambiguous cells.",
    ),
    "ambiguous_note": (
        "Cellules ambiguës exclues : {count} (référence NA, plusieurs valeurs valables). "
        "Leur classement par le programme est déduit des agrégats.",
        "Ambiguous cells excluded: {count} (reference NA, several valid values). Their runner "
        "classification is inferred from aggregates.",
    ),
    "decision": ("Décision", "Decision"),
    "genuine_title": (
        "Valeurs fausses non reclassées ({count})",
        "Wrong values not reclassified ({count})",
    ),
    "accepted": ("acceptée", "accepted"),
    "genuine_error": ("erreur réelle", "genuine error"),
    "justification": ("Justification", "Justification"),
    "details": ("Détails : OCR et sélection des pages", "Details: OCR and page selection"),
    "evidence_card": ("Valeur inspectée", "Inspected value"),
    "raw_field": ("identifiant : {field}", "identifier: {field}"),
    "quote_original": (
        "Citation (langue d’origine du PDF)",
        "Quote (original PDF language)",
    ),
}

# Readable field labels for the microcontroller profile; unknown fields keep their id.
FIELD_LABELS: dict[str, tuple[str, str]] = {
    "architecture": ("Architecture", "Architecture"),
    "max_clock_mhz": ("Fréquence max (MHz)", "Max clock (MHz)"),
    "flash_kb": ("Mémoire flash (Ko)", "Flash memory (KB)"),
    "ram_kb": ("RAM (Ko)", "RAM (KB)"),
    "supply_voltage_min_v": ("Tension d’alimentation min (V)", "Min supply voltage (V)"),
    "supply_voltage_max_v": ("Tension d’alimentation max (V)", "Max supply voltage (V)"),
    "gpio_count": ("Nombre de GPIO", "GPIO count"),
    "package": ("Boîtier", "Package"),
    "operating_temp_max_c": ("Température max (°C)", "Max operating temp (°C)"),
}

# Readable labels for the PV inverter profile (STEG onduleurs template fields).
FIELD_LABELS |= {
    "rated_ac_power": ("Puissance AC (W)", "Rated AC power (W)"),
    "max_ac_apparent_power": ("Puissance apparente max (VA)", "Max apparent power (VA)"),
    "max_dc_voltage": ("Tension DC max (V)", "Max DC voltage (V)"),
    "mppt_count": ("Nombre de MPPT", "MPPT count"),
    "min_mppt_voltage": ("Tension MPPT min (V)", "Min MPPT voltage (V)"),
    "max_mppt_voltage": ("Tension MPPT max (V)", "Max MPPT voltage (V)"),
    "dc_input_voltage_min": ("Tension d’entrée min (V)", "Min input voltage (V)"),
    "dc_input_voltage_max": ("Tension d’entrée max (V)", "Max input voltage (V)"),
    "nominal_ac_voltage": ("Tension de sortie (V)", "Output voltage (V)"),
    "max_ac_current": ("Courant AC max (A)", "Max AC current (A)"),
    "max_efficiency": ("Rendement max (%)", "Max efficiency (%)"),
    "euro_efficiency": ("Rendement européen (%)", "Euro efficiency (%)"),
    "phases": ("Phases", "Phases"),
    "ip_rating": ("Indice de protection", "IP rating"),
    "weight": ("Poids (kg)", "Weight (kg)"),
    **{
        f"{stem}{index}": (label, english)
        for index in range(1, 5)
        for stem, label, english in (
            (
                "idc_max_mppt",
                f"Courant DC max MPPT {index} (A)",
                f"Max DC current MPPT {index} (A)",
            ),
            ("isc_max_mppt", f"Courant Isc MPPT {index} (A)", f"Max Isc MPPT {index} (A)"),
            ("inputs_per_mppt", f"Entrées MPPT {index}", f"Inputs MPPT {index}"),
        )
    },
}

# Known validation messages (agents/validation.py), translated at display time only.
_REASON_PATTERNS: tuple[tuple[re.Pattern[str], Any], ...] = (
    (
        re.compile(
            r"quoted row has different values across columns; "
            r"manual review needed to confirm model column"
        ),
        "la ligne citée contient des valeurs différentes selon les colonnes ; "
        "vérifier manuellement la colonne du modèle",
    ),
    (
        re.compile(
            r"quote contains family/ceiling phrasing \(([^)]*)\); "
            r"verify value applies to target model"
        ),
        r"la citation contient une formule de famille ou de plafond (\1) ; "
        r"vérifier que la valeur s’applique au modèle",
    ),
    (
        re.compile(r"target model tokens not found in PDF: (.*)"),
        r"référence exacte du modèle absente du PDF : \1",
    ),
    (
        re.compile(
            r"page (\d+) has no text layer and OCR (is unavailable|failed \((.*?)\)|returned no "
            r"text); NA values may reflect unreadable scanned content"
        ),
        lambda m: (
            f"page {m.group(1)} sans couche de texte et OCR "
            + (
                "indisponible"
                if m.group(2) == "is unavailable"
                else "sans texte"
                if m.group(2) == "returned no text"
                else f"en échec ({m.group(3)})"
            )
            + " ; les NA peuvent venir d’un contenu scanné illisible"
        ),
    ),
    (
        re.compile(r"extracted from OCR page (\d+); manual review needed"),
        r"valeur extraite d’une page OCR (\1) ; relecture manuelle nécessaire",
    ),
)

# Document-identity caveats documented in docs/results/final2_analysis.md (manual
# title-page check); shown only for the models present in the selected batch.
DOCUMENT_NOTES: dict[str, tuple[str, str]] = {
    "espressif__esp32-s2": (
        "document du module ESP32-S2-SOLO (34 p.), pas la fiche de la puce",
        "ESP32-S2-SOLO module datasheet (34 p.), not the chip datasheet",
    ),
    "stmicroelectronics__stm32f030f4p6": (
        "fiche de famille DS9773 : la référence exacte n’y figure pas",
        "family datasheet DS9773: the exact part number is absent",
    ),
}

# Presentation defaults (each falls back gracefully when the folder is absent).
DEFAULT_BATCHES = ("final2_mcu30", "final_mcu30")
DEFAULT_EVAL = "eval_mcu10_v2"
DEFAULT_EVAL_PAIR = ("eval_mcu10_draftkey", "eval_mcu10_v2")
OUTDATED_EVALS = frozenset({"eval_mcu10_final"})
PROOF_DEFAULT = ("stmicroelectronics__stm32f103c8", "max_clock_mhz")
SUPPLEMENT_PATH = Path(__file__).resolve().parents[1] / "config" / "eval_supplement.yaml"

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


def _lang(language: str | None) -> str:
    if language is not None:
        return language
    import streamlit as st

    return st.session_state.get("language", "fr")


def field_label(name: str, *, language: str | None = None) -> str:
    """Readable label for a schema field; unknown fields keep their raw identifier."""
    if name.upper() == "OVERALL":
        return tr("OVERALL", language=language)
    pair = FIELD_LABELS.get(name)
    if pair is None:
        return name
    return pair[1 if _lang(language) == "en" else 0]


def translate_reason(reason: str, *, language: str | None = None) -> str:
    """French display of known validation messages; stored text is never modified."""
    if not reason or _lang(language) == "en":
        return reason
    text = reason
    for pattern, replacement in _REASON_PATTERNS:
        text = pattern.sub(replacement, text)
    return text[:1].upper() + text[1:] if text != reason else text


def pct_status(count: int, total: int) -> str:
    """``"29 (96.7%)"`` for a status bar label."""
    return f"{count} ({count / total:.1%})" if total else str(count)


def eval_display_name(path: Path, *, language: str | None = None) -> str:
    """Folder name, flagged when the evaluation is known to be outdated."""
    if path.name in OUTDATED_EVALS:
        return tr("outdated", language=language, name=path.name)
    return path.name


def pct_text(num: int, den: int) -> str:
    """``"54.4% (142/261)"``; ``N/A`` when the denominator is zero."""
    if den <= 0:
        return TRANSLATIONS["unmeasurable"][0]
    return f"{num / den:.1%} ({num}/{den})"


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
    # Post-validation values: non-NA count over (validated models x fields).
    non_na_values: int = 0
    value_slots: int = 0
    # Distinct (model, field) pairs with at least one WARNING / ERROR issue.
    flagged_warning_values: int = 0
    flagged_error_values: int = 0
    # Individual issue records (one value may carry several).
    warning_records: int = 0
    error_records: int = 0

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
    non_na = slots = 0
    flagged: dict[str, set[tuple[str, str]]] = {"WARNING": set(), "ERROR": set()}
    records: Counter[str] = Counter()
    for job in jobs:
        validation = job.data.get("validation")
        if isinstance(validation, dict):
            warning_count += _as_int(validation.get("warning_count"))
            error_count += _as_int(validation.get("error_count"))
            values = validation.get("values")
            if isinstance(values, dict):
                for entry in values.values():
                    slots += 1
                    value = entry.get("value") if isinstance(entry, dict) else entry
                    non_na += value not in (None, NA)
            for issue in validation.get("issues", []) or []:
                if not isinstance(issue, dict):
                    continue
                severity = str(issue.get("severity", "")).upper()
                records[severity] += 1
                if severity in flagged and issue.get("field"):
                    flagged[severity].add((job.model_id, str(issue["field"])))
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
        non_na_values=non_na,
        value_slots=slots,
        flagged_warning_values=len(flagged["WARNING"]),
        flagged_error_values=len(flagged["ERROR"]),
        warning_records=records["WARNING"],
        error_records=records["ERROR"],
    )


@dataclass(frozen=True)
class Acquisition:
    """Where each batch PDF came from, from stored metadata plus manual_models.txt.

    ``automatic`` means "obtained by the automatic search/download and kept"; it
    says nothing about whether the document is the right datasheet.
    """

    automatic: tuple[str, ...]
    manual: tuple[str, ...]
    not_acquired: tuple[str, ...]
    shared_pdfs: tuple[tuple[str, ...], ...]
    identity_warnings: tuple[tuple[str, str], ...]


def build_acquisition(jobs: list[JobState], manual_ids: set[str] | None) -> Acquisition:
    manual_ids = manual_ids or set()
    automatic: list[str] = []
    manual: list[str] = []
    missing: list[str] = []
    by_hash: dict[str, list[str]] = {}
    identity: list[tuple[str, str]] = []
    for job in jobs:
        if not job.data.get("pdf_path"):
            missing.append(job.model_id)
        elif job.model_id in manual_ids:
            manual.append(job.model_id)
        else:
            automatic.append(job.model_id)
        sha = job.data.get("sha256")
        if sha:
            by_hash.setdefault(str(sha), []).append(job.model_id)
        validation = job.data.get("validation")
        if isinstance(validation, dict):
            for issue in validation.get("issues", []) or []:
                if isinstance(issue, dict) and not issue.get("field"):
                    identity.append((job.model_id, str(issue.get("reason") or "")))
    return Acquisition(
        automatic=tuple(automatic),
        manual=tuple(manual),
        not_acquired=tuple(missing),
        shared_pdfs=tuple(tuple(ids) for ids in by_hash.values() if len(ids) > 1),
        identity_warnings=tuple(identity),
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
class ScoreLine:
    """Hand-calculated score from adjusted runner counts (never runner output)."""

    tp: int
    wrong: int
    fn: int
    fp: int
    tn: int

    @property
    def precision(self) -> tuple[int, int]:
        return self.tp, self.tp + self.wrong + self.fp

    @property
    def recall(self) -> tuple[int, int]:
        return self.tp, self.tp + self.wrong + self.fn

    @property
    def na_correctness(self) -> tuple[int, int]:
        return self.tn, self.tn + self.fp


@dataclass(frozen=True)
class Supplement:
    """Supplementary scores for one evaluation, built from ``config/eval_supplement.yaml``."""

    source: str
    ambiguous_count: int
    accepted: tuple[dict[str, str], ...]
    strict_excluded: ScoreLine
    semantic_excluded: ScoreLine
    remaining_mismatches: tuple[EvalMismatch, ...]


def load_supplement(data: EvaluationData, path: Path = SUPPLEMENT_PATH) -> Supplement | None:
    """Supplementary scores, only when the decision file covers this evaluation.

    Returns ``None`` (nothing displayed) when the file is missing or invalid, the
    folder is not listed, or the listed decisions do not match the runner files
    (an accepted mismatch absent from ``eval_mismatches.csv``, or more excluded
    cells than the runner counted).
    """
    try:
        import yaml

        config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        entry = (config.get("evaluations") or {}).get(data.folder.name)
    except (OSError, ValueError, AttributeError, ImportError):
        return None
    except Exception:  # noqa: BLE001 - yaml errors must not break the dashboard
        return None
    if not isinstance(entry, dict):
        return None
    ambiguous = entry.get("ambiguous_cells") or []
    accepted = entry.get("accepted_mismatches") or []
    if not isinstance(ambiguous, list) or not isinstance(accepted, list):
        return None
    if not all(isinstance(item, dict) for item in [*ambiguous, *accepted]):
        return None
    overall = data.overall
    amb_fp = sum(1 for cell in ambiguous if str(cell.get("runner_class")) == "fp")
    amb_tn = sum(1 for cell in ambiguous if str(cell.get("runner_class")) == "tn")
    if amb_fp + amb_tn != len(ambiguous) or amb_fp > overall.fp or amb_tn > overall.tn:
        return None
    mismatch_keys = {(item.model_id, item.field) for item in data.mismatches}
    accepted_keys = {(str(a.get("model_id")), str(a.get("field"))) for a in accepted}
    if not accepted_keys <= mismatch_keys or len(accepted_keys) != len(accepted):
        return None
    strict = ScoreLine(
        tp=overall.tp,
        wrong=overall.wrong_values,
        fn=overall.fn,
        fp=overall.fp - amb_fp,
        tn=overall.tn - amb_tn,
    )
    semantic = ScoreLine(
        tp=strict.tp + len(accepted),
        wrong=strict.wrong - len(accepted),
        fn=strict.fn,
        fp=strict.fp,
        tn=strict.tn,
    )
    return Supplement(
        source=str(entry.get("source") or path.name),
        ambiguous_count=len(ambiguous),
        accepted=tuple({str(k): str(v) for k, v in a.items()} for a in accepted),
        strict_excluded=strict,
        semantic_excluded=semantic,
        remaining_mismatches=tuple(
            item for item in data.mismatches if (item.model_id, item.field) not in accepted_keys
        ),
    )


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
        .block-container { padding-top: 1.4rem; padding-bottom: 1rem; max-width: 1600px; }
        h1 { font-size: 1.65rem !important; padding-bottom: 0.1rem !important; }
        h2, h3 { margin-top: 0.35rem !important; margin-bottom: 0.15rem !important;
                 padding-top: 0.2rem !important; padding-bottom: 0.1rem !important; }
        div[data-testid="stMetricValue"] { font-size: 1.45rem; }
        div[data-testid="stMetricLabel"] p { font-size: 0.82rem; white-space: normal; }
        div[data-testid="stVerticalBlock"] { gap: 0.55rem; }
        .dash-badge {
            display: inline-block;
            padding: 0.12rem 0.5rem;
            border-radius: 999px;
            font-size: 0.76rem;
            font-weight: 600;
            white-space: nowrap;
        }
        .badge-green { background: #d1fae5; color: #047857; }
        .badge-orange { background: #fef3c7; color: #b45309; }
        .badge-red { background: #fee2e2; color: #b91c1c; }
        .badge-grey { background: #e2e8f0; color: #475569; }
        .dash-scroll { width: 100%; overflow-x: auto; }
        .dash-flag { color: #B91C1C; font-size: 0.8rem; white-space: nowrap; }
        .dash-nowrap { white-space: nowrap; }
        .dash-muted { color: #64748b; font-size: 0.78rem; }
        .dash-table { width: 100%; border-collapse: collapse; font-size: 0.88rem; }
        .dash-table th {
            text-align: left;
            padding: 0.4rem 0.55rem;
            border-bottom: 1px solid rgba(148, 163, 184, 0.45);
            font-size: 0.74rem;
            text-transform: uppercase;
            letter-spacing: 0.03em;
            white-space: nowrap;
        }
        .dash-table td {
            padding: 0.38rem 0.55rem;
            border-bottom: 1px solid rgba(148, 163, 184, 0.18);
            vertical-align: top;
            white-space: pre-wrap;
            word-break: normal;
            overflow-wrap: normal;
            hyphens: none;
            max-width: 34rem;
        }
        .dash-table th:first-child, .dash-table td:first-child { min-width: 11rem; }
        .dash-table td { min-width: 4.5rem; }
        .dash-card {
            border: 1px solid rgba(148, 163, 184, 0.45);
            border-radius: 0.6rem;
            padding: 0.8rem 1rem;
        }
        .dash-card .dash-big { font-size: 1.6rem; font-weight: 700; }
        .dash-quote {
            border-left: 4px solid #f59e0b;
            background: rgba(254, 243, 199, 0.45);
            padding: 0.5rem 0.75rem;
            margin: 0.4rem 0;
            font-family: ui-monospace, Consolas, monospace;
            font-size: 0.9rem;
            white-space: pre-wrap;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _badge(code: str) -> str:
    colour = STATUS_COLOURS.get(code, "grey")
    text = tr(code) if code in TRANSLATIONS else code
    return f'<span class="dash-badge badge-{colour}">{html.escape(text)}</span>'


def _nowrap(text: str) -> str:
    return f'<span class="dash-nowrap">{html.escape(text)}</span>'


def _table(st: Any, headers: list[str], rows: list[list[str]]) -> None:
    """Escaped by callers; HTML tables wrap evidence without truncation."""
    head = "".join(f"<th>{html.escape(tr(key))}</th>" for key in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    st.markdown(
        f'<div class="dash-scroll"><table class="dash-table"><thead><tr>{head}</tr></thead>'
        f"<tbody>{body}</tbody></table></div>",
        unsafe_allow_html=True,
    )


def arrow_table(rows: list[dict[str, object]]) -> Any:
    """Rows -> ``pyarrow.Table`` for ``st.vega_lite_chart`` (no pandas on that path).

    Columns mixing types (e.g. a number and ``"—"``) are rendered as text.
    """
    import pyarrow as pa

    columns: list[str] = []
    for row in rows:
        columns.extend(key for key in row if key not in columns)
    data: dict[str, list[object]] = {}
    for column in columns:
        values = [row.get(column) for row in rows]
        kinds = {type(value) for value in values if value is not None}
        if kinds <= {int, float} and kinds == {int, float}:
            values = [None if value is None else float(value) for value in values]
        elif len(kinds) > 1 or not kinds <= {int, float, str, bool}:
            values = [None if value is None else str(value) for value in values]
        data[column] = values
    return pa.table(data) if data else pa.table({"": []})


def _cell_text(value: object) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _html_table(st: Any, rows: list[dict[str, object]]) -> None:
    """Escaped HTML table whose keys are already display labels.

    Used instead of ``st.dataframe``: in a live Streamlit server ``st.dataframe``
    inspects column dtypes with pandas, which some Windows hosts block (Smart App
    Control). Numbers are right-aligned; every cell is HTML-escaped.
    """
    if not rows:
        return
    columns: list[str] = []
    for row in rows:
        columns.extend(key for key in row if key not in columns)
    head = "".join(f"<th>{html.escape(column)}</th>" for column in columns)
    body = []
    for row in rows:
        cells = []
        for column in columns:
            value = row.get(column)
            numeric = isinstance(value, int | float) and not isinstance(value, bool)
            style = ' style="text-align:right"' if numeric else ""
            cells.append(f"<td{style}>{html.escape(_cell_text(value))}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    st.markdown(
        f'<div class="dash-scroll"><table class="dash-table"><thead><tr>{head}</tr></thead>'
        f"<tbody>{''.join(body)}</tbody></table></div>",
        unsafe_allow_html=True,
    )


def _frame(st: Any, rows: list[dict[str, object]]) -> None:
    """Translate table headers at the presentation boundary (HTML, no pandas)."""
    _html_table(st, [{tr(key): value for key, value in row.items()} for row in rows])


def _hbar(
    st: Any,
    rows: list[dict[str, object]],
    *,
    axis_title: str,
    percent: bool = False,
    colours: list[str] | None = None,
) -> None:
    """Horizontal bars with a readable label per bar (rows: label, value, text).

    A plain Vega-Lite spec fed with a ``pyarrow.Table``: Streamlit serializes Arrow
    tables directly, so charts never import pandas (blocked on some Windows hosts).
    """
    if not rows:
        return
    order = [str(row["label"]) for row in rows]
    x: dict[str, Any] = {"field": "value", "type": "quantitative", "title": axis_title}
    if percent:
        x["scale"] = {"domain": [0, 118]}
        x["axis"] = {"values": [0, 25, 50, 75, 100]}
    else:
        peak = max(float(row["value"] or 0) for row in rows) or 1.0
        x["scale"] = {"domain": [0, peak * 1.35]}  # room for the value label
    y = {
        "field": "label",
        "type": "nominal",
        "sort": order,
        "title": None,
        "axis": {"labelLimit": 360, "labelFontSize": 13, "labelPadding": 6},
    }
    bar: dict[str, Any] = {"mark": {"type": "bar", "cornerRadiusEnd": 3}}
    if colours:
        bar["encoding"] = {
            "color": {
                "field": "label",
                "type": "nominal",
                "legend": None,
                "scale": {"domain": order, "range": colours},
            }
        }
    else:
        bar["mark"]["color"] = PALETTE["green"]
    height = max(170, 38 * len(rows) + 40)
    spec = {
        "height": height,
        "encoding": {"x": x, "y": y},
        "layer": [
            bar,
            {
                "mark": {"type": "text", "align": "left", "dx": 4, "fontSize": 13},
                "encoding": {"text": {"field": "text", "type": "nominal"}},
            },
        ],
    }
    st.vega_lite_chart(arrow_table(rows), spec, width="stretch", height=height)


def _metric(container: Any, key: str, value: object, help_text: str | None = None) -> None:
    import streamlit as st

    with container.container(border=True):
        st.metric(tr(key), value, help=help_text)


def _default_index(folders: list[Path], preferred: str, fallback: int = 0) -> int:
    return next((i for i, path in enumerate(folders) if path.name == preferred), fallback)


def _first_present(folders: list[Path], names: tuple[str, ...], fallback: int = 0) -> int:
    for name in names:
        index = _default_index(folders, name, -1)
        if index >= 0:
            return index
    return fallback


def _render_overview(
    st: Any,
    overview: Overview,
    acquisition: Acquisition | None = None,
    *,
    has_manual_file: bool = False,
) -> None:
    total = overview.total_models
    first = st.columns(5)
    _metric(first[0], "submitted", total)
    _metric(first[1], "validated_n", f"{overview.validated} ({overview.validated_pct:.1f}%)")
    _metric(first[2], "FAILED", overview.failed)
    _metric(first[3], "NOT_FOUND", overview.not_found)
    _metric(first[4], "non_na_values", overview.non_na_values)

    second = st.columns(5)
    _metric(second[0], "overall_coverage", pct_text(overview.non_na_values, overview.value_slots))
    _metric(second[1], "flagged_values", overview.flagged_warning_values)
    _metric(second[2], "warning_records", overview.warning_records)
    _metric(second[3], "error_issues", overview.error_records)
    _metric(second[4], "tokens", f"{overview.total_tokens:,}")
    st.caption(tr("overview_notes", validated=overview.validated))

    if acquisition is not None and has_manual_file:
        st.subheader(tr("acquisition"))
        acq = st.columns(3)
        _metric(acq[0], "auto_retained", len(acquisition.automatic))
        _metric(acq[1], "manual_supplied", len(acquisition.manual))
        _metric(acq[2], "not_acquired", len(acquisition.not_acquired))
        st.caption(tr("acquisition_notes"))
        language = _lang(None)
        notes: list[str] = []
        present = {*acquisition.automatic, *acquisition.manual, *acquisition.not_acquired}
        for model_id, pair in DOCUMENT_NOTES.items():
            if model_id in present:
                notes.append(f"**{model_id}** : {pair[1 if language == 'en' else 0]}")
        for model_id, reason in acquisition.identity_warnings:
            notes.append(f"**{model_id}** : {translate_reason(reason)}")
        for group in acquisition.shared_pdfs:
            notes.append(tr("shared_pdf", models=", ".join(group)))
        for model_id in acquisition.not_acquired:
            notes.append(f"**{model_id}** : {tr('not_acquired').lower()}")
        with st.expander(tr("document_caveats"), expanded=False):
            st.markdown("\n".join(f"- {line}" for line in notes) if notes else tr("no_caveats"))

    left, right = st.columns(2)
    with left:
        st.subheader(tr("status_chart"))
        shown = [code for code, count in overview.status_counts.items() if count]
        _hbar(
            st,
            [
                {
                    "label": tr(code),
                    "value": overview.status_counts[code],
                    "text": pct_status(overview.status_counts[code], total),
                }
                for code in shown
            ],
            axis_title=tr("models"),
            colours=[PALETTE[STATUS_COLOURS.get(code, "grey")] for code in shown],
        )
    with right:
        st.subheader(tr("latency"))
        _hbar(
            st,
            [
                {
                    "label": tr(step),
                    "value": round(overview.step_means[step], 3),
                    "text": f"{overview.step_means[step]:.2f} s",
                }
                for step in STEP_LATENCY_KEYS
            ],
            axis_title=tr("mean_s"),
        )
        with st.expander(tr("latency_table")):
            _frame(
                st,
                [
                    {
                        "step": tr(step),
                        "total_s": round(overview.step_totals[step], 3),
                        "mean_s": round(overview.step_means[step], 3),
                        "samples": overview.step_counts[step],
                    }
                    for step in STEP_LATENCY_KEYS
                ],
            )
            st.caption(
                tr(
                    "time_caption",
                    seconds=overview.total_time_s,
                    validated=overview.validated,
                    total=overview.total_models,
                )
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
            else f"{_nowrap(row.host)} {_badge(row.source_kind)}"
        )
        if not row.pdf_path:
            pdf = "—"
        else:
            name = row.pdf_path.replace("\\", "/").rsplit("/", 1)[-1]
            pdf = (
                f'<span class="dash-nowrap" title="{html.escape(row.pdf_path, quote=True)}">'
                f"{html.escape(name)}</span>"
            )
            if not row.pdf_exists:
                pdf += f' <span class="dash-flag">({html.escape(tr("missing"))})</span>'
        failure = html.escape(row.failure_reason)
        if len(failure) > 120:
            failure = failure[:117] + "…"
        note = DOCUMENT_NOTES.get(row.model_id)
        if note:
            text = html.escape(note[1 if language == "en" else 0])
            pdf += f'<br><span class="dash-muted">{text}</span>'
        body.append(
            [_nowrap(row.label), _badge(row.status)]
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
                    f'<div style="white-space:pre-wrap;overflow-wrap:break-word">'
                    f"{html.escape(row.failure_reason)}</div>",
                    unsafe_allow_html=True,
                )


def _render_quality(st: Any, jobs: list[JobState]) -> None:
    quality = build_quality(jobs)
    if quality.validated_models == 0:
        st.info(tr("no_validation"))
        return

    st.caption(
        tr("coverage_caption", validated=quality.validated_models, total=quality.total_models)
    )
    ordered = sorted(quality.coverage, key=lambda item: -item.coverage)
    left, right = st.columns([3, 2])
    with left:
        st.subheader(tr("field_coverage"))
        _hbar(
            st,
            [
                {
                    "label": field_label(item.field),
                    "value": round(item.coverage * 100, 1),
                    "text": f"{item.coverage:.1%} ({item.non_na}/{item.validated_models})",
                }
                for item in ordered
            ],
            axis_title=tr("coverage"),
            percent=True,
        )
    with right:
        st.subheader(tr("warnings"))
        st.caption(tr("warning_count", count=quality.warning_total))
        if quality.warnings_by_reason:
            _table(
                st,
                ["reason", "warnings"],
                [
                    [
                        html.escape(
                            tr("no_reason")
                            if reason == "(no reason recorded)"
                            else translate_reason(reason)
                        ),
                        str(count),
                    ]
                    for reason, count in quality.warnings_by_reason
                ],
            )
        else:
            st.info(tr("no_warnings"))

    if quality.na_everywhere:
        st.warning(tr("all_na", fields=", ".join(field_label(f) for f in quality.na_everywhere)))

    with st.expander(tr("by_model")):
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


def _render_supplement(st: Any, data: EvaluationData, supplement: Supplement) -> None:
    language = _lang(None)
    st.subheader(tr("supplementary"))
    st.caption(tr("supplementary_caption", source=supplement.source))
    rows = []
    for key, line in (
        ("strict_excluded", supplement.strict_excluded),
        ("semantic_excluded", supplement.semantic_excluded),
    ):
        rows.append(
            {
                "calc": tr(key),
                "precision": pct_text(*line.precision),
                "recall": pct_text(*line.recall),
                "na_correctness": pct_text(*line.na_correctness),
            }
        )
    _frame(st, rows)
    st.caption(tr("ambiguous_note", count=supplement.ambiguous_count))

    st.markdown(f"**{tr('accepted_title', count=len(supplement.accepted))}**")
    by_key = {(item.model_id, item.field): item for item in data.mismatches}
    table = []
    for decision in supplement.accepted:
        item = by_key.get((decision.get("model_id", ""), decision.get("field", "")))
        table.append(
            {
                "model_id": decision.get("model_id", ""),
                "expected": item.expected if item else "",
                "predicted": item.predicted if item else "",
                "justification": decision.get("en" if language == "en" else "fr", ""),
            }
        )
    _frame(st, table)
    if supplement.remaining_mismatches:
        st.markdown(f"**{tr('genuine_title', count=len(supplement.remaining_mismatches))}**")
        _frame(
            st,
            [
                {
                    "model_id": item.model_id,
                    "field": field_label(item.field),
                    "expected": item.expected,
                    "predicted": item.predicted,
                    "decision": tr("genuine_error"),
                }
                for item in supplement.remaining_mismatches
            ],
        )
    st.warning(
        tr(
            "remaining_errors",
            mismatches=len(supplement.remaining_mismatches),
            fp=supplement.strict_excluded.fp,
        )
    )


def _render_evaluation(st: Any, eval_folders: list[Path]) -> None:
    if not eval_folders:
        st.info(tr("no_eval"))
        return

    language = st.session_state.get("language", "fr")
    chosen = st.selectbox(
        tr("eval_folder"),
        options=eval_folders,
        index=_default_index(eval_folders, DEFAULT_EVAL),
        format_func=lambda path: eval_display_name(path, language=language),
        key="eval_folder",
    )
    try:
        data = load_evaluation(chosen)
    except (OSError, ValueError):
        st.error(tr("eval_unreadable", path=chosen))
        return

    overall = data.overall
    st.subheader(tr("official_results"))
    metrics = st.columns(4)
    _metric(metrics[0], "precision", format_pct(overall.precision))
    _metric(metrics[1], "recall", format_pct(overall.recall))
    _metric(metrics[2], "na_correctness", format_pct(overall.na_correctness))
    _metric(metrics[3], "page_accuracy", format_pct(overall.page_accuracy))
    st.caption(
        tr(
            "official_caption",
            name=data.folder.name,
            p=f"{overall.tp}/{overall.tp + overall.wrong_values + overall.fp}",
            r=f"{overall.tp}/{overall.tp + overall.wrong_values + overall.fn}",
            n=f"{overall.tn}/{overall.tn + overall.fp}",
            pg=f"{overall.page_matches}/{overall.page_checked}",
        )
        + " "
        + tr(
            "eval_caption",
            name=data.folder.name,
            models=len(data.models),
            support=overall.support,
        )
    )

    with st.container():  # stacked full-width tables (readable on a projector)
        st.markdown(f"**{tr('field_metrics')}**")
        _frame(
            st,
            [
                {
                    "field": field_label(item.field),
                    "support": item.support,
                    "precision": format_pct(item.precision),
                    "recall": format_pct(item.recall),
                    "na_correctness": format_pct(item.na_correctness),
                    "page_accuracy": format_pct(item.page_accuracy),
                    "wrong_values": item.wrong_values,
                }
                for item in data.fields
            ],
        )
        st.markdown(f"**{tr('wrong_values')}**")
        if data.mismatches:
            _frame(
                st,
                [
                    {
                        "model_id": item.model_id,
                        "field": field_label(item.field),
                        "expected": item.expected,
                        "predicted": item.predicted,
                    }
                    for item in data.mismatches
                ],
            )
        else:
            st.info(tr("no_wrong"))

    supplement = load_supplement(data)
    if supplement is not None:
        _render_supplement(st, data, supplement)

    with st.expander(tr("details")):
        ocr = [item for item in data.models if item.ocr_notes]
        st.markdown(f"**{tr('ocr_warnings')}**")
        if ocr:
            _frame(
                st,
                [
                    {"model_id": item.model_id, "notes": translate_reason(item.ocr_notes)}
                    for item in ocr
                ],
            )
        else:
            st.info(tr("no_ocr"))
        pages = [item for item in data.models if item.page_selection_note]
        st.markdown(f"**{tr('page_warnings')}**")
        if pages:
            _frame(
                st,
                [{"model_id": item.model_id, "pages_sent": item.pages_sent} for item in pages],
            )
        else:
            st.info(tr("no_page_warnings"))


def _render_compare(st: Any, batches: list[Path], eval_folders: list[Path]) -> None:
    language = st.session_state.get("language", "fr")
    st.subheader(tr("runs"))
    st.caption(tr("compare_caution"))
    if len(batches) < 2:
        st.info(tr("need_runs", count=len(batches)))
    else:
        b_index = _first_present(batches, DEFAULT_BATCHES, 1)
        a_name = "final_mcu30" if batches[b_index].name == "final2_mcu30" else "baseline_mcu30"
        first_col, second_col = st.columns(2)
        run_a = first_col.selectbox(
            tr("run_a"),
            options=batches,
            index=_default_index(batches, a_name),
            format_func=lambda path: path.name,
            key="compare_run_a",
        )
        run_b = second_col.selectbox(
            tr("run_b"),
            options=batches,
            index=b_index,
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
                a, b = comparison.first, comparison.second
                label_a = tr("snapshot_header", side="A", name=run_a.name)
                label_b = tr("snapshot_header", side="B", name=run_b.name)
                lines = [
                    ("models", a.total_models, b.total_models),
                    (
                        "validated_rate",
                        f"{a.validated_pct:.1f}% ({a.validated}/{a.total_models})",
                        f"{b.validated_pct:.1f}% ({b.validated}/{b.total_models})",
                    ),
                    ("failed_models", a.failed, b.failed),
                    ("non_na_values", a.non_na_values, b.non_na_values),
                    (
                        "overall_coverage",
                        pct_text(a.non_na_values, a.value_slots),
                        pct_text(b.non_na_values, b.value_slots),
                    ),
                    ("flagged_values", a.flagged_warning_values, b.flagged_warning_values),
                    ("warning_records", a.warning_records, b.warning_records),
                    ("error_issues", a.error_records, b.error_records),
                    ("tokens", f"{a.total_tokens:,}", f"{b.total_tokens:,}"),
                    ("measured_time", round(a.total_time_s, 2), round(b.total_time_s, 2)),
                ]
                _html_table(
                    st,
                    [
                        {tr("metric"): tr(key), label_a: value_a, label_b: value_b}
                        for key, value_a, value_b in lines
                    ],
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
        index=_default_index(eval_folders, DEFAULT_EVAL_PAIR[0]),
        format_func=lambda path: eval_display_name(path, language=language),
        key="compare_eval_a",
    )
    eval_b = second_col.selectbox(
        tr("eval_b"),
        options=eval_folders,
        index=_default_index(eval_folders, DEFAULT_EVAL_PAIR[1], 1),
        format_func=lambda path: eval_display_name(path, language=language),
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
    # Three narrow tables instead of one 19-column table (readable on a projector).
    for group in (
        ("precision", "recall"),
        ("na_correctness", "page_accuracy"),
        ("wrong_values", "warnings"),
    ):
        st.markdown(f"**{' · '.join(tr(metric) for metric in group)}**")
        display_rows = []
        for row in deltas:
            display: dict[str, object] = {tr("field"): field_label(str(row["field"]))}
            for metric in group:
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
        _html_table(st, display_rows)


def _render_proof(st: Any, jobs: list[JobState], folder: Path) -> None:
    by_id = {j.model_id: j for j in jobs}
    ids = list(by_id)
    model_id = st.selectbox(
        tr("model"),
        options=ids,
        index=ids.index(PROOF_DEFAULT[0]) if PROOF_DEFAULT[0] in by_id else 0,
        format_func=lambda m: f"{by_id[m].manufacturer} {by_id[m].model} ({m})",
        key="proof_model",
    )
    job = by_id[model_id]
    rows = build_proof_rows(job)
    if not rows:
        st.info(tr("no_values"))
        return

    def cell(row: dict[str, object], key: str) -> str:
        raw = row.get(key)
        if key == "status":
            return _badge(str(raw)) if raw else ""
        if key == "field":
            return _nowrap(field_label(str(raw)))
        if key == "value":
            return html.escape(display_value(raw))
        if key == "reason":
            return html.escape(translate_reason(str(raw))) if raw else ""
        return html.escape(str(raw)) if raw is not None else ""

    headers = ["field", "value", "unit", "page", "snippet", "status", "reason"]
    _table(st, headers, [[cell(row, key) for key in headers] for row in rows])

    cited = [row for row in rows if row["page"]]
    if not cited:
        st.info(tr("no_page"))
        return

    labels = [
        tr("page_label", field=field_label(str(row["field"])), page=row["page"]) for row in cited
    ]
    default = next(
        (
            i
            for i, row in enumerate(cited)
            if model_id == PROOF_DEFAULT[0] and row["field"] == PROOF_DEFAULT[1]
        ),
        0,
    )
    index = st.selectbox(
        tr("evidence"),
        options=range(len(cited)),
        index=default,
        format_func=lambda i: labels[i],
        key="proof_evidence",
    )
    chosen = cited[index]
    page_number = _as_int(chosen["page"])
    snippet = chosen["snippet"] if isinstance(chosen["snippet"], str) else None

    left, right = st.columns([2, 3])
    with left:
        unit = f" {chosen['unit']}" if chosen.get("unit") else ""
        reason = translate_reason(str(chosen.get("reason") or ""))
        st.markdown(
            f'<div class="dash-card"><div class="dash-muted">{html.escape(tr("evidence_card"))}'
            f"</div><div><b>{html.escape(field_label(str(chosen['field'])))}</b> "
            f'<span class="dash-muted">{html.escape(tr("raw_field", field=str(chosen["field"])))}'
            f'</span></div><div class="dash-big">{html.escape(display_value(chosen["value"]))}'
            f"{html.escape(unit)}</div><div>{html.escape(tr('page'))} {page_number} · "
            f"{_badge(str(chosen.get('status') or ''))}</div>"
            f'<div class="dash-muted" style="margin-top:0.5rem">'
            f"{html.escape(tr('quote_original'))}</div>"
            f'<div class="dash-quote">{html.escape(snippet or "—")}</div>'
            + (f"<div>{html.escape(reason)}</div>" if reason else "")
            + "</div>",
            unsafe_allow_html=True,
        )

    with right:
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
    st.caption(f"{tr('readonly')} {tr('stations')}")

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
                index=_first_present(batches, DEFAULT_BATCHES),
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
    with st.sidebar:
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
            _render_overview(
                st,
                build_overview(jobs),
                build_acquisition(jobs, manual),
                has_manual_file=manual is not None,
            )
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
