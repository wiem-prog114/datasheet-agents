"""Offline tests for the evaluation runner (fake LLM, temporary ground_truth.csv)."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pymupdf

from adapters.gemini_llm import LLMCallError
from adapters.pdf_reader import PyMuPDFReader
from domain.models import LLMResponse
from eval.runner import load_ground_truth, run_evaluation


class FakeEvalLLM:
    """Fake LLMProvider returning per-model replies (or raising errors) with cache flags."""

    def __init__(self, outcomes_by_model: dict[str, tuple[str | Exception, bool]]) -> None:
        self.outcomes = outcomes_by_model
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
        for model_name, (outcome, is_cached) in self.outcomes.items():
            if model_name in prompt:
                if isinstance(outcome, Exception):
                    raise outcome
                return LLMResponse(
                    text=outcome,
                    model="fake-gemini-2.5",
                    tokens_in=120,
                    tokens_out=30,
                    cached=is_cached,
                )
        raise AssertionError("prompt did not match any configured model")


def _make_pdf(dest: Path, pages_text: list[str]) -> Path:
    doc = pymupdf.open()
    for text in pages_text:
        p = doc.new_page(width=500, height=400)
        p.insert_text((30, 40), text)
    doc.save(dest)
    doc.close()
    return dest


def _write_gt(path: Path, rows: list[list[str]], *, bom: bool = True) -> None:
    encoding = "utf-8-sig" if bom else "utf-8"
    with path.open("w", encoding=encoding, newline="") as fh:
        writer = csv.writer(fh, delimiter=";")
        writer.writerow(["Fabricant", "Modèle", "Champ", "Valeur", "Unité", "Fichier", "Page"])
        writer.writerows(rows)


def test_load_ground_truth_supports_bom_and_no_bom(tmp_path: Path):
    rows = [
        ["Acme", "M1", "rated_ac_power", "5000", "W", "m1.pdf", "1"],
        ["Acme", "M1", "ip_rating", "NA", "", "m1.pdf", ""],
    ]
    with_bom = tmp_path / "gt_bom.csv"
    no_bom = tmp_path / "gt_nobom.csv"
    _write_gt(with_bom, rows, bom=True)
    _write_gt(no_bom, rows, bom=False)

    assert load_ground_truth(with_bom) == load_ground_truth(no_bom)
    [m] = load_ground_truth(no_bom)
    assert m.manufacturer == "Acme" and m.model == "M1" and m.pdf_file == "m1.pdf"
    assert m.entries["rated_ac_power"].page == 1
    assert m.entries["ip_rating"].value == "NA"


def test_eval_metrics_normalization_page_accuracy_cache_and_failures(tmp_path: Path):
    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()
    _make_pdf(
        pdf_dir / "m1.pdf",
        [
            "Acme M1\nRated power: 5,000 W\nProtection: IP 66\nGrid: 1~ NPE 220/230",
            "Acme M1\nMax efficiency: 97.6 %",
        ],
    )
    _make_pdf(pdf_dir / "m2.pdf", ["Acme M2\nRated power: 3000 W"])
    _make_pdf(pdf_dir / "m3.pdf", ["Acme M3\nRated power: 4000 W"])

    gt_path = tmp_path / "ground_truth.csv"
    _write_gt(
        gt_path,
        [
            # M1 (uncached): 5,000 == 5000, IP 66 == IP66, 220/230 != 230 (mismatch!),
            # max_efficiency matches value but predicted page 2 vs ref page 1 (page mismatch),
            # euro_efficiency is NA == NA (TN).
            ["Acme", "M1", "rated_ac_power", "5000", "W", "m1.pdf", "1"],
            ["Acme", "M1", "ip_rating", "IP66", "", "m1.pdf", "1"],
            ["Acme", "M1", "nominal_ac_voltage", "220/230", "V", "m1.pdf", "1"],
            ["Acme", "M1", "max_efficiency", "97.6", "%", "m1.pdf", "1"],
            ["Acme", "M1", "euro_efficiency", "NA", "", "m1.pdf", ""],
            # M2 (cached): 3000 == 3000 on page 1
            ["Acme", "M2", "rated_ac_power", "3000", "W", "m2.pdf", "1"],
            # M3 (fails with HTTP 503): must continue and not count as wrong values
            ["Acme", "M3", "rated_ac_power", "4000", "W", "m3.pdf", "1"],
        ],
        bom=True,
    )

    m1_reply = json.dumps(
        {
            "values": [
                {
                    "field": "rated_ac_power",
                    "value": 5000,
                    "unit": "W",
                    "page": 1,
                    "snippet": "Rated power: 5,000 W",
                    "confidence": 0.95,
                },
                {
                    "field": "ip_rating",
                    "value": "IP 66",
                    "page": 1,
                    "snippet": "Protection: IP 66",
                    "confidence": 0.95,
                },
                {
                    "field": "nominal_ac_voltage",
                    "value": 230,
                    "unit": "V",
                    "page": 1,
                    "snippet": "Grid: 1~ NPE 220/230",
                    "confidence": 0.85,
                },
                {
                    "field": "max_efficiency",
                    "value": 97.6,
                    "unit": "%",
                    "page": 2,
                    "snippet": "Max efficiency: 97.6 %",
                    "confidence": 0.9,
                },
            ]
        }
    )
    m2_reply = json.dumps(
        {
            "values": [
                {
                    "field": "rated_ac_power",
                    "value": 3000,
                    "unit": "W",
                    "page": 1,
                    "snippet": "Rated power: 3000 W",
                    "confidence": 0.95,
                }
            ]
        }
    )

    llm = FakeEvalLLM(
        {
            "M1": (m1_reply, False),
            "M2": (m2_reply, True),
            "M3": (LLMCallError("HTTP 503 Service Unavailable"), False),
        }
    )
    out_dir = tmp_path / "eval_out"
    report = run_evaluation(
        ground_truth_path=gt_path,
        pdf_dir=pdf_dir,
        out_dir=out_dir,
        pdf_reader=PyMuPDFReader(),
        llm=llm,
    )

    # Reference-only CSV labels/values never leaked into prompts
    for prompt in llm.prompts:
        assert "ground_truth" not in prompt.lower()
        assert "fabricant" not in prompt.lower()

    # Model counts & failure isolation
    assert report.total_models == 3
    assert report.succeeded_models == 2
    assert report.failed_models == 1
    assert report.cached_models == 1
    assert report.uncached_models == 1
    assert report.llm_models_used == ("fake-gemini-2.5",)

    # Real tokens/latency exclude cached M2
    assert report.real_tokens_in == 120
    assert report.real_tokens_out == 30
    m2_res = next(m for m in report.models if m.model == "M2")
    assert m2_res.cached is True
    assert m2_res.real_tokens_in == 0 and m2_res.real_tokens_out == 0
    assert m2_res.real_latency_s is None

    m3_res = next(m for m in report.models if m.model == "M3")
    assert m3_res.status == "FAILED"
    assert "HTTP 503" in (m3_res.error or "")
    assert m3_res.wrong_values == 0

    # Overall metrics: TP=4 (M1 power/ip/eff + M2 power), Wrong=1 (220/230 vs 230), TN=1
    assert report.overall.tp == 4
    assert report.overall.wrong_values == 1
    assert report.overall.tn == 1
    assert report.overall.precision == 0.8
    assert report.overall.recall == 0.8
    assert report.overall.na_correctness == 1.0

    # Page accuracy tracked separately: 5 checked (M1:4 + M2:1), 4 matched (M1 eff was p.2 vs p.1)
    assert report.overall.page_checked == 5
    assert report.overall.page_matches == 4
    assert report.overall.page_accuracy == 0.8

    # Mismatch list contains 220/230 vs 230
    assert len(report.mismatches) == 1
    mm = report.mismatches[0]
    assert mm.field == "nominal_ac_voltage" and mm.expected == "220/230" and mm.predicted == "230"

    # Exports written
    assert (out_dir / "eval_summary.csv").is_file()
    assert (out_dir / "eval_models.csv").is_file()
    assert (out_dir / "eval_mismatches.csv").is_file()
    md = (out_dir / "eval_report.md").read_text(encoding="utf-8")
    assert "220/230" in md and "cached" in md and "HTTP 503" in md
