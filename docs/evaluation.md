# Evaluation Metrics

The evaluation runner (`eval/runner.py`) compares the output of `ExtractionAgent` + `ValidationAgent` against a manual reference CSV (`Fabricant;Modèle;Champ;Valeur;Unité;Fichier;Page`). Reference values are **never** passed to the LLM prompt or agents; they are used only after extraction and validation finish.

## Normalization rules

- **Format-only normalization:**
  - Missing values (`""` or `"NA"`) are treated as `NA`.
  - Numbers ignore thousands/decimal formatting differences (`"5,000"` = `5000`, `"97,6"` = `97.6`).
  - Strings ignore case, whitespace, and punctuation (`"IP 66"` = `"IP66"`).
- **Content differences stay mismatches:**
  - Ranges or multi-value strings such as `"220/230"` vs `"230"` are **not** normalized into equality; they are counted as **Wrong Values** and listed in the mismatches report.

## Outcome categories (per `(model, field)` on succeeded models)

- **TP (True Positive):** reference is non-`NA`, predicted is non-`NA`, and both match after format normalization.
- **Wrong Value (mismatch):** reference is non-`NA`, predicted is non-`NA`, and they do **not** match.
- **FN (False Negative):** reference is non-`NA`, predicted is `NA`.
- **FP (False Positive):** reference is `NA`, predicted is non-`NA`.
- **TN (True Negative):** reference is `NA`, predicted is `NA`.

## Reported metrics (per field and overall)

- **Precision:** $\frac{\text{TP}}{\text{TP} + \text{Wrong Value} + \text{FP}}$ — share of non-`NA` predictions that match the reference (`N/A` when there are no non-`NA` predictions).
- **Recall:** $\frac{\text{TP}}{\text{TP} + \text{Wrong Value} + \text{FN}}$ — share of non-`NA` reference values that were extracted correctly (`N/A` when there are no non-`NA` reference values).
- **NA Correctness:** $\frac{\text{TN}}{\text{TN} + \text{FP}}$ — share of reference `NA` fields where the pipeline also returned `NA` (`N/A` when there are no reference `NA` fields).
- **Page Accuracy:** tracked **separately** from value correctness. Among pairs where both the reference `Page` and the predicted `page` are present (non-`NA`), the share where `predicted.page == reference.Page` (`N/A` when no pages can be compared).
- **Wrong Values:** count of **Wrong Value** mismatches (listed individually in `eval_mismatches.csv` and `eval_report.md`).
- **Warnings:** count of `Severity.WARNING` validation issues emitted by `ValidationAgent`.

## Failed models & cache accounting

- **Failed models:** If a model errors during PDF reading, extraction, or validation (e.g., HTTP 503 or missing PDF), it is marked `FAILED` with its error message, excluded from field accuracy and wrong-value counts, and the runner continues with the remaining models.
- **Cached vs. uncached runs:** Each model reports `cached=True` when all its `LLMProvider` calls came from the on-disk cache. Cached runs are **excluded** from `real_tokens_in`, `real_tokens_out`, `real_total_latency_s`, and `real_avg_latency_s` so cache hits never distort real API cost or latency.
