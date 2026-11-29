"""Evaluation runner (Person B): compares Extraction + Validation against ground_truth.csv.

Reads ``eval/ground_truth.csv`` (long format: ``Fabricant;Modèle;Champ;Valeur;Unité;Fichier;Page``)
using ``utf-8-sig`` and ``;``. Reference values never enter prompts or agents; they are used
only after extraction + validation finish.

Usage:
    python -m eval.runner
"""

from __future__ import annotations

import csv
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import typer
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field

from adapters.csv_exporter import CsvExporter
from adapters.gemini_llm import GeminiLLMProvider
from adapters.ocr_tesseract import TesseractOCRProvider, parse_ocr_languages
from adapters.pdf_reader import PyMuPDFReader
from adapters.profile_loader import DEFAULT_PROFILE, load_profile
from agents.extraction import (
    DEFAULT_MAX_CHARS,
    DEFAULT_MAX_PAGES,
    ExtractionAgent,
    parse_number_token,
)
from agents.validation import ValidationAgent, ValidationRules
from config.settings import Settings
from domain.models import NA, CleanedModel, ExtractedValue, LLMResponse, Severity
from domain.naming import compact, safe_token
from domain.schema import ExtractionSchema, FieldSpec, FieldType
from ports.llm import LLMProvider
from ports.ocr import OCRProvider
from ports.pdf_reader import PDFReader

DEFAULT_GROUND_TRUTH = Path("eval/ground_truth.csv")
DEFAULT_PDF_DIR = Path("data/pdfs")
DEFAULT_OUT_DIR = Path("data/eval")

_REQUIRED_COLUMNS = ("Fabricant", "Modèle", "Champ", "Valeur", "Unité", "Fichier", "Page")


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class GroundTruthEntry(_Frozen):
    field: str
    value: str
    unit: str | None = None
    page: int | None = None


class GroundTruthModel(_Frozen):
    model_id: str
    manufacturer: str
    model: str
    pdf_file: str
    entries: dict[str, GroundTruthEntry]


class MismatchRecord(_Frozen):
    model_id: str
    field: str
    expected: str
    expected_unit: str | None = None
    predicted: str
    predicted_unit: str | None = None
    expected_page: int | None = None
    predicted_page: int | None = None


class FieldMetrics(_Frozen):
    field: str
    support: int = 0
    expected_non_na: int = 0
    expected_na: int = 0
    tp: int = 0
    wrong_values: int = 0
    fn: int = 0
    fp: int = 0
    tn: int = 0
    precision: float | None = None
    recall: float | None = None
    na_correctness: float | None = None
    page_checked: int = 0
    page_matches: int = 0
    page_accuracy: float | None = None
    ocr_warnings: int = 0
    ocr_notes: str = ""
    pages_sent: str = ""
    page_selection_note: str = ""
    warnings: int = 0


class ModelEvalResult(_Frozen):
    model_id: str
    manufacturer: str
    model: str
    pdf_file: str
    status: str  # "OK" | "FAILED"
    error: str | None = None
    llm_model: str | None = None
    cached: bool = False
    real_tokens_in: int = 0
    real_tokens_out: int = 0
    real_latency_s: float | None = None
    warnings: int = 0
    wrong_values: int = 0
    page_checked: int = 0
    page_matches: int = 0
    page_accuracy: float | None = None
    ocr_warnings: int = 0
    ocr_notes: str = ""
    pages_sent: str = ""
    page_selection_note: str = ""


class EvaluationReport(_Frozen):
    total_models: int
    succeeded_models: int
    failed_models: int
    cached_models: int
    uncached_models: int
    llm_models_used: tuple[str, ...]
    real_tokens_in: int
    real_tokens_out: int
    real_total_latency_s: float
    real_avg_latency_s: float | None
    overall: FieldMetrics
    per_field: list[FieldMetrics]
    models: list[ModelEvalResult]
    mismatches: list[MismatchRecord] = Field(default_factory=list)


class _CacheTrackingLLM:
    """Transparent LLMProvider wrapper to observe whether calls hit the cache."""

    def __init__(self, inner: LLMProvider) -> None:
        self._inner = inner
        self.calls: list[LLMResponse] = []

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        json_schema: dict[str, Any] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        resp = self._inner.complete(
            prompt, system=system, json_schema=json_schema, temperature=temperature
        )
        self.calls.append(resp)
        return resp


# --------------------------------------------------------------- CSV loading


def _parse_int_or_none(raw: str | None) -> int | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned or cleaned.upper() == NA:
        return None
    try:
        return int(cleaned)
    except ValueError:
        return None


def load_ground_truth(path: Path) -> list[GroundTruthModel]:
    """Read ``ground_truth.csv`` (``;`` separator, UTF-8 with or without BOM)."""
    path = Path(path)
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh, delimiter=";")
        headers = {h.strip() for h in (reader.fieldnames or [])}
        missing_cols = [c for c in _REQUIRED_COLUMNS if c not in headers]
        if missing_cols:
            raise ValueError(f"missing columns in {path}: {missing_cols}")

        grouped: dict[tuple[str, str, str], dict[str, GroundTruthEntry]] = {}
        for row in reader:
            clean_row = {
                k.strip(): (v.strip() if v is not None else "") for k, v in row.items() if k
            }
            mfr = clean_row.get("Fabricant", "")
            mdl = clean_row.get("Modèle", "")
            champ = clean_row.get("Champ", "")
            fichier = clean_row.get("Fichier", "")
            if not mfr or not mdl or not champ:
                continue
            val = clean_row.get("Valeur", "") or NA
            unit = clean_row.get("Unité", "") or None
            page = _parse_int_or_none(clean_row.get("Page"))

            key = (mfr, mdl, fichier)
            grouped.setdefault(key, {})[champ] = GroundTruthEntry(
                field=champ, value=val, unit=unit, page=page
            )

    models: list[GroundTruthModel] = []
    for (mfr, mdl, fichier), entries in grouped.items():
        model_id = f"{safe_token(mfr).lower()}__{safe_token(mdl).lower()}"
        models.append(
            GroundTruthModel(
                model_id=model_id,
                manufacturer=mfr,
                model=mdl,
                pdf_file=fichier,
                entries=entries,
            )
        )
    return models


# -------------------------------------------------------------- comparison


def _is_na_text(raw: str | None) -> bool:
    return raw is None or not raw.strip() or raw.strip().upper() == NA


def _normalize_numeric(raw: str) -> float | None:
    cleaned = raw.strip().rstrip("~").strip()
    # Reject ranges or slash pairs like '220/230' or '65 - 600' so they stay mismatches.
    if "/" in cleaned or any(sep in cleaned[1:] for sep in ("-", "–")):
        return None
    return parse_number_token(cleaned)


def values_match(expected: str, predicted: ExtractedValue, spec: FieldSpec | None) -> bool:
    """Format-only comparison: 'IP 66' == 'IP66', '5,000' == 5000, '220/230' != '230'."""
    if _is_na_text(expected) or predicted.is_na:
        return _is_na_text(expected) and predicted.is_na

    pred_str = str(predicted.value).strip()
    exp_str = expected.strip()

    if spec is not None and spec.type in (FieldType.NUMBER, FieldType.INTEGER):
        exp_num = _normalize_numeric(exp_str)
        pred_num = (
            float(predicted.value)
            if not isinstance(predicted.value, bool) and isinstance(predicted.value, (int, float))
            else _normalize_numeric(pred_str)
        )
        if exp_num is not None and pred_num is not None:
            return math.isclose(exp_num, pred_num, rel_tol=1e-6, abs_tol=1e-9)
        return compact(exp_str) == compact(pred_str)

    if spec is not None and spec.type is FieldType.BOOLEAN:
        return exp_str.lower() == pred_str.lower()

    if spec is not None and spec.type is FieldType.DATE:
        return exp_str == pred_str

    return compact(exp_str) == compact(pred_str)


def _ratio(num: int, den: int) -> float | None:
    return round(num / den, 4) if den > 0 else None


@dataclass
class _Counts:
    tp: int = 0
    wrong: int = 0
    fn: int = 0
    fp: int = 0
    tn: int = 0
    page_checked: int = 0
    page_matches: int = 0
    warnings: int = 0

    def to_metrics(self, field: str) -> FieldMetrics:
        support = self.tp + self.wrong + self.fn + self.fp + self.tn
        return FieldMetrics(
            field=field,
            support=support,
            expected_non_na=self.tp + self.wrong + self.fn,
            expected_na=self.fp + self.tn,
            tp=self.tp,
            wrong_values=self.wrong,
            fn=self.fn,
            fp=self.fp,
            tn=self.tn,
            precision=_ratio(self.tp, self.tp + self.wrong + self.fp),
            recall=_ratio(self.tp, self.tp + self.wrong + self.fn),
            na_correctness=_ratio(self.tn, self.tn + self.fp),
            page_checked=self.page_checked,
            page_matches=self.page_matches,
            page_accuracy=_ratio(self.page_matches, self.page_checked),
            warnings=self.warnings,
        )


# ------------------------------------------------------------------ runner


def run_evaluation(
    *,
    ground_truth_path: Path = DEFAULT_GROUND_TRUTH,
    pdf_dir: Path = DEFAULT_PDF_DIR,
    out_dir: Path = DEFAULT_OUT_DIR,
    pdf_reader: PDFReader,
    llm: LLMProvider,
    ocr: OCRProvider | None = None,
    ocr_languages: tuple[str, ...] = ("eng",),
    max_pages: int = DEFAULT_MAX_PAGES,
    max_chars: int = DEFAULT_MAX_CHARS,
    profile: str = DEFAULT_PROFILE,
    schema: ExtractionSchema | None = None,
    rules: ValidationRules | None = None,
) -> EvaluationReport:
    """Run extraction + validation on all ground-truth models and export reports."""
    if schema is None or rules is None:
        prof_schema, prof_rules = load_profile(profile)
        schema = schema or prof_schema
        rules = rules or prof_rules
    gt_models = load_ground_truth(ground_truth_path)
    pdf_dir = Path(pdf_dir)
    out_dir = Path(out_dir)

    tracker = _CacheTrackingLLM(llm)
    multi_value_fields = {name for name, r in rules.ranges.items() if r.allow_slash_values}
    extractor = ExtractionAgent(
        pdf_reader,
        tracker,
        schema,
        ocr=ocr,
        ocr_languages=ocr_languages,
        max_pages=max_pages,
        max_chars=max_chars,
        multi_value_fields=multi_value_fields,
    )
    validator = ValidationAgent(schema, rules)

    field_counts: dict[str, _Counts] = defaultdict(_Counts)
    model_results: list[ModelEvalResult] = []
    mismatches: list[MismatchRecord] = []
    llm_models_seen: list[str] = []

    for row_idx, gt in enumerate(gt_models, start=1):
        pdf_path = pdf_dir / gt.pdf_file
        cleaned = CleanedModel(
            model_id=gt.model_id,
            manufacturer=gt.manufacturer,
            model=gt.model,
            source_row=row_idx,
        )
        tracker.calls.clear()
        try:
            pages = extractor.prepare_pages(pdf_path)
            extraction = extractor.run(cleaned, pdf_path, pages=pages)
            validation = validator.run(extraction, cleaned, pages)
        except Exception as exc:  # noqa: BLE001 - isolate one model's failure
            model_results.append(
                ModelEvalResult(
                    model_id=gt.model_id,
                    manufacturer=gt.manufacturer,
                    model=gt.model,
                    pdf_file=gt.pdf_file,
                    status="FAILED",
                    error=f"{type(exc).__name__}: {exc}",
                )
            )
            continue

        if extraction.llm_model and extraction.llm_model not in llm_models_seen:
            llm_models_seen.append(extraction.llm_model)

        all_cached = bool(tracker.calls) and all(c.cached for c in tracker.calls)
        real_tok_in = sum(c.tokens_in for c in tracker.calls if not c.cached)
        real_tok_out = sum(c.tokens_out for c in tracker.calls if not c.cached)
        real_lat = None if all_cached else extraction.latency_s

        warning_issues = [i for i in validation.issues if i.severity is Severity.WARNING]
        for issue in warning_issues:
            if issue.field is not None:
                field_counts[issue.field].warnings += 1

        model_wrong = 0
        model_page_checked = 0
        model_page_matches = 0

        for field_name, ref in gt.entries.items():
            fc = field_counts[field_name]
            pred = validation.result.values.get(
                field_name, ExtractedValue.na(field_name, source_file=str(pdf_path))
            )
            spec = schema.get(field_name) if field_name in schema.field_names else None
            exp_is_na = _is_na_text(ref.value)

            if exp_is_na and pred.is_na:
                fc.tn += 1
            elif exp_is_na and not pred.is_na:
                fc.fp += 1
            elif not exp_is_na and pred.is_na:
                fc.fn += 1
            elif values_match(ref.value, pred, spec):
                fc.tp += 1
            else:
                fc.wrong += 1
                model_wrong += 1
                mismatches.append(
                    MismatchRecord(
                        model_id=gt.model_id,
                        field=field_name,
                        expected=ref.value,
                        expected_unit=ref.unit,
                        predicted=str(pred.value),
                        predicted_unit=pred.unit,
                        expected_page=ref.page,
                        predicted_page=pred.page,
                    )
                )

            # Page accuracy tracked separately from value correctness.
            if not exp_is_na and ref.page is not None and not pred.is_na and pred.page is not None:
                fc.page_checked += 1
                model_page_checked += 1
                if pred.page == ref.page:
                    fc.page_matches += 1
                    model_page_matches += 1

        pages_sent_str = (
            f"{', '.join(str(p) for p in extractor.last_selected_pages)} "
            f"({len(extractor.last_selected_pages)}/{extractor.last_total_pages})"
            if extractor.last_selected_pages
            else ""
        )
        model_results.append(
            ModelEvalResult(
                model_id=gt.model_id,
                manufacturer=gt.manufacturer,
                model=gt.model,
                pdf_file=gt.pdf_file,
                status="OK",
                llm_model=extraction.llm_model,
                cached=all_cached,
                real_tokens_in=real_tok_in,
                real_tokens_out=real_tok_out,
                real_latency_s=real_lat,
                warnings=len(warning_issues) + len(extractor.last_ocr_warnings),
                wrong_values=model_wrong,
                page_checked=model_page_checked,
                page_matches=model_page_matches,
                page_accuracy=_ratio(model_page_matches, model_page_checked),
                ocr_warnings=len(extractor.last_ocr_warnings),
                ocr_notes="; ".join(extractor.last_ocr_warnings),
                pages_sent=pages_sent_str,
                page_selection_note=extractor.last_page_selection_note or "",
            )
        )

    ordered_fields = list(dict.fromkeys([*schema.field_names, *field_counts.keys()]))
    per_field = [field_counts[f].to_metrics(f) for f in ordered_fields if f in field_counts]

    overall_counts = _Counts()
    for fc in field_counts.values():
        overall_counts.tp += fc.tp
        overall_counts.wrong += fc.wrong
        overall_counts.fn += fc.fn
        overall_counts.fp += fc.fp
        overall_counts.tn += fc.tn
        overall_counts.page_checked += fc.page_checked
        overall_counts.page_matches += fc.page_matches
    overall_counts.warnings = sum(m.warnings for m in model_results if m.status == "OK")

    succeeded = [m for m in model_results if m.status == "OK"]
    failed = [m for m in model_results if m.status == "FAILED"]
    uncached = [m for m in succeeded if not m.cached]
    cached_count = sum(1 for m in succeeded if m.cached)
    real_total_lat = round(sum(m.real_latency_s or 0.0 for m in uncached), 4)
    real_avg_lat = round(real_total_lat / len(uncached), 4) if uncached else None

    report = EvaluationReport(
        total_models=len(model_results),
        succeeded_models=len(succeeded),
        failed_models=len(failed),
        cached_models=cached_count,
        uncached_models=len(uncached),
        llm_models_used=tuple(llm_models_seen),
        real_tokens_in=sum(m.real_tokens_in for m in uncached),
        real_tokens_out=sum(m.real_tokens_out for m in uncached),
        real_total_latency_s=real_total_lat,
        real_avg_latency_s=real_avg_lat,
        overall=overall_counts.to_metrics("OVERALL"),
        per_field=per_field,
        models=model_results,
        mismatches=mismatches,
    )
    export_report(report, out_dir)
    return report


# ------------------------------------------------------------------ exports


def _fmt_pct(val: float | None) -> str:
    return f"{val:.1%}" if val is not None else "N/A"


def export_report(report: EvaluationReport, out_dir: Path) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    exporter = CsvExporter()

    summary_rows = [m.model_dump(mode="json") for m in [*report.per_field, report.overall]]
    exporter.export(summary_rows, out_dir / "eval_summary.csv")

    model_rows = [m.model_dump(mode="json") for m in report.models]
    exporter.export(model_rows, out_dir / "eval_models.csv")

    mismatch_rows = [m.model_dump(mode="json") for m in report.mismatches]
    exporter.export(mismatch_rows, out_dir / "eval_mismatches.csv")

    md = _render_markdown(report)
    (out_dir / "eval_report.md").write_text(md, encoding="utf-8")


def _render_markdown(report: EvaluationReport) -> str:
    llms = ", ".join(report.llm_models_used) if report.llm_models_used else "none"
    avg_lat = (
        f"{report.real_avg_latency_s:.2f}s"
        if report.real_avg_latency_s is not None
        else "N/A (all cached)"
    )
    lines = [
        "# Evaluation Report",
        "",
        f"- **Models:** {report.total_models} total ({report.succeeded_models} OK, "
        f"{report.failed_models} FAILED)",
        f"- **Cache:** {report.uncached_models} uncached, {report.cached_models} cached "
        "(cached runs excluded from real latency and token cost)",
        f"- **LLM model(s):** {llms}",
        f"- **Real tokens (uncached):** in={report.real_tokens_in}, out={report.real_tokens_out}",
        f"- **Real latency (uncached):** total={report.real_total_latency_s:.2f}s, avg={avg_lat}",
        "",
        "## Field & Overall Metrics",
        "",
        "| Field | Support | Precision | Recall | NA Correctness | "
        "Page Accuracy | Wrong Values | Warnings |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for m in [*report.per_field, report.overall]:
        lines.append(
            f"| {m.field} | {m.support} | {_fmt_pct(m.precision)} | {_fmt_pct(m.recall)} | "
            f"{_fmt_pct(m.na_correctness)} | {_fmt_pct(m.page_accuracy)} | "
            f"{m.wrong_values} | {m.warnings} |"
        )

    lines.extend(
        [
            "",
            "## Per-Model Results",
            "",
            "| Model ID | Status | Cached | LLM | Real Tokens (in/out) | "
            "Real Latency | Wrong | Page Acc | Warnings |",
            "|---|---|---|---|---:|---:|---:|---:|---:|",
        ]
    )
    for r in report.models:
        if r.status == "FAILED":
            tok_col = "N/A"
            lat_col = "N/A"
        elif r.cached:
            tok_col = "cached (0)"
            lat_col = "cached (N/A)"
        else:
            tok_col = f"{r.real_tokens_in}/{r.real_tokens_out}"
            lat_col = f"{r.real_latency_s:.2f}s" if r.real_latency_s is not None else "N/A"
        lines.append(
            f"| {r.model_id} | {r.status} | {r.cached} | {r.llm_model or '-'} | "
            f"{tok_col} | {lat_col} | {r.wrong_values} | "
            f"{_fmt_pct(r.page_accuracy)} | {r.warnings} |"
        )

    if report.mismatches:
        lines.extend(
            [
                "",
                "## Mismatches (Wrong Values)",
                "",
                "| Model ID | Field | Expected | Predicted | Expected Page | Predicted Page |",
                "|---|---|---|---|---:|---:|",
            ]
        )
        for mm in report.mismatches:
            exp_u = f" {mm.expected_unit}" if mm.expected_unit else ""
            pred_u = f" {mm.predicted_unit}" if mm.predicted_unit else ""
            lines.append(
                f"| {mm.model_id} | {mm.field} | {mm.expected}{exp_u} | "
                f"{mm.predicted}{pred_u} | {mm.expected_page or '-'} | {mm.predicted_page or '-'} |"
            )

    failed = [r for r in report.models if r.status == "FAILED"]
    if failed:
        lines.extend(["", "## Failed Models", ""])
        for r in failed:
            lines.append(f"- **{r.model_id}** (`{r.pdf_file}`): {r.error}")

    ocr_warned = [r for r in report.models if r.ocr_notes]
    if ocr_warned:
        lines.extend(["", "## OCR Warnings", ""])
        for r in ocr_warned:
            lines.append(f"- **{r.model_id}** (`{r.pdf_file}`): {r.ocr_notes}")

    page_skipped = [r for r in report.models if r.page_selection_note]
    if page_skipped:
        lines.extend(["", "## Page Selection (Long Datasheets)", ""])
        for r in page_skipped:
            lines.append(f"- **{r.model_id}** (`{r.pdf_file}`): {r.page_selection_note}")

    return "\n".join(lines) + "\n"


def main(
    ground_truth: Annotated[
        Path, typer.Option(help="Path to ground_truth.csv")
    ] = DEFAULT_GROUND_TRUTH,
    pdf_dir: Annotated[Path, typer.Option(help="Folder containing PDFs")] = DEFAULT_PDF_DIR,
    out_dir: Annotated[Path, typer.Option(help="Output folder for CSV/Markdown")] = DEFAULT_OUT_DIR,
    profile: Annotated[str, typer.Option(help="Product profile name")] = DEFAULT_PROFILE,
    ocr_lang: Annotated[
        str,
        typer.Option("--ocr-lang", help="Tesseract OCR language(s), e.g. 'eng' or 'eng+deu'."),
    ] = "eng",
    max_pages: Annotated[
        int,
        typer.Option("--max-pages", min=1, help="Max pages sent to LLM for long datasheets."),
    ] = DEFAULT_MAX_PAGES,
    max_chars: Annotated[
        int,
        typer.Option("--max-chars", min=1000, help="Max prompt chars sent to LLM for long PDFs."),
    ] = DEFAULT_MAX_CHARS,
) -> None:
    """Run offline-capable evaluation against ground_truth.csv."""
    load_dotenv(override=False)
    settings = Settings.from_env()
    llm = GeminiLLMProvider.from_settings(settings)
    ocr_provider = TesseractOCRProvider()
    ocr = ocr_provider if ocr_provider.is_available() else None
    report = run_evaluation(
        ground_truth_path=ground_truth,
        pdf_dir=pdf_dir,
        out_dir=out_dir,
        pdf_reader=PyMuPDFReader(),
        llm=llm,
        ocr=ocr,
        ocr_languages=parse_ocr_languages(ocr_lang),
        max_pages=max_pages,
        max_chars=max_chars,
        profile=profile,
    )
    typer.echo(
        f"Evaluated {report.total_models} models "
        f"({report.succeeded_models} OK, {report.failed_models} FAILED) -> {out_dir}"
    )
    for r in report.models:
        if r.ocr_notes:
            typer.echo(f"  [WARNING] {r.model_id} (ocr): {r.ocr_notes}")
        if r.page_selection_note:
            typer.echo(f"  [WARNING] {r.model_id} (pages): {r.page_selection_note}")


if __name__ == "__main__":
    typer.run(main)
