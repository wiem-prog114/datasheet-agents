# Evaluation annex (10 models x 9 fields = 90 cells, key v2)

Source of runner figures: `data/eval_mcu10_v2/` (`eval_summary.csv`, `eval_mismatches.csv`,
`eval_models.csv`), produced by `eval/runner.py` on the 10 reference PDFs in `data/gt_pdfs`.
Runner definitions (`eval/runner.py`, `to_metrics`):
precision = tp / (tp + wrong + fp); recall = tp / (tp + wrong + fn);
NA correctness = tn / (tn + fp). Matching is format-only (numbers compared as numbers,
text compared after whitespace/case compaction).

Runner totals (OVERALL row): tp 27, wrong 6, fn 43, fp 6, tn 8
(76 cells with a reference value, 14 cells with reference NA).

## A. Scores

### A.1 Official scores (output by the runner, unchanged)

| Metric | Count | Score |
|---|---:|---:|
| Precision (strict) | 27/39 | 69.2% |
| Recall (strict) | 27/76 | 35.5% |
| NA correctness | 8/14 | 57.1% |
| Page accuracy | 17/33 | 51.5% |
| Wrong values | 6 | |

### A.2 Supplementary scores (calculated by hand from the runner counts, NOT output by the runner)

| Scoring | Precision | Recall | NA correctness |
|---|---:|---:|---:|
| Strict, ambiguous cells excluded (section C) | 27/36 = 75.0% | 27/76 = 35.5% | 5/8 = 62.5% |
| Lenient (5 architecture cases accepted, section B), ambiguous cells excluded | 32/36 = 88.9% | 32/76 = 42.1% | 5/8 = 62.5% |

How they are calculated:
- Excluding the 6 ambiguous cells removes 3 fp and 3 tn (section C). This gives tp 27, wrong 6,
  fp 3 and tn 5. Recall does not change: the excluded cells have reference NA, so they were
  never in the recall denominator.
- Lenient: the 5 architecture mismatches (section B) move from wrong to tp, so tp = 32 and
  wrong = 1 (RP2040 gpio_count). The denominators stay the same.
- Page accuracy does not change (17/33). The excluded cells have reference NA, so the runner
  never checked their pages.

For comparison, the draft key (before the independent review; `data/eval_mcu10_draftkey`, same
cached extractions, same pages sent): precision 30/39 = 76.9%, recall 30/82 = 36.6% (runner output).
The drop from draft to v2 is not caused by new errors. Three cells that the system predicted
correctly against the draft key now have reference NA, so the runner counts them as fp (section C).
The six wrong values are identical in both runs.

## B. Architecture mismatches (classified by hand, decision by the students)

Decision rule: the `architecture` field asks for the CPU architecture/core family. Core count and
bit width are not required. A shorter value that names the right architecture is accepted, even
when it gives less detail.

| Model | Reference | System | Decision | Justification |
|---|---|---|---|---|
| ESP32-S3 | Xtensa dual-core 32-bit LX7 | Xtensa 32-bit LX7 | accepted | same core (Xtensa LX7); only the core count is missing |
| ESP32-C3 | 32-bit RISC-V single-core | RISC-V 32-bit | accepted | same architecture (32-bit RISC-V); only "single-core" is missing |
| RP2040 | Dual ARM Cortex-M0+ | ARM Cortex-M0+ | accepted | same core (Cortex-M0+); only the core count is missing |
| ATmega328P | 8-bit AVR RISC | AVR | accepted, less detailed | AVR is the correct architecture; the bit width and "RISC" are missing |
| ATmega2560 | 8-bit AVR RISC | AVR | accepted, less detailed | AVR is the correct architecture; the bit width and "RISC" are missing |

With all five accepted, architecture is 6/6 among the predicted values (the runner's strict
result is 1/6).

**Genuine error (not reclassified):** RP2040 `gpio_count`, reference 30, system 36. Of the six
wrong-value mismatches, it is the only one that is a genuine error. It is not the only error
overall: after the ambiguous cells are excluded, 3 false positives still count against
precision. These are cells where the reference is NA but the system gave a value
(2 `package`, 1 `operating_temp_max_c`), and they were not reclassified.
The RP2040 quote exists on its cited page (p27), but it comes from the wrong line. Checking that
the quote exists cannot catch this kind of error.

## C. Ambiguous cells (reference NA, rule 7: several valid values for the bare model name)

| Model | Field | Why | System output (v2 run) | Runner class |
|---|---|---|---|---|
| RP2040 | supply_voltage_min_v | several supply rails | 1.62 V, p599 | fp |
| RP2040 | supply_voltage_max_v | several supply rails | 3.63 V, p599 | fp |
| RP2350 | supply_voltage_min_v | several supply rails | NA | tn |
| RP2350 | supply_voltage_max_v | several supply rails | NA | tn |
| RP2350 | gpio_count | variants A (30) and B (48) | NA | tn |
| nRF52840 | supply_voltage_max_v | VDDH 5.5 V vs VDD 3.6 V | 5.5 V, p2 | fp |

**The "System output" column is INFERRED, not read directly.** The runner does not write
predictions cell by cell. The values above are deduced from the aggregate counts of two runs
that used the same cached extractions, as follows:
- Draft-key run: supply min and max had 0 wrong values, and the draft reference values were
  RP2040 1.62/3.63 V p599, RP2350 2.7/5.5 V p1342, nRF52840 vmax 5.5 V p2.
- Per-model page_checked (counted only when both the reference and the prediction are non-NA):
  RP2040 went from 5 to 3, nRF52840 from 5 to 4, and RP2350 was 0 in both runs. page_matches
  fell by the same amounts, so the predicted pages equal the draft pages.
- The v2 fp totals agree: 1 for supply_voltage_min_v and 2 for supply_voltage_max_v. RP2350
  p1342 was not among the 15 pages sent to the LLM.

The three predicted values are each correct for one supply rail. They are counted as fp only
because the reference cannot choose a single value. As rule 1 requires, they were not put back
into the key after the system output was seen.

## D. Verification of the reference key

1. Drafted by an AI agent from the 10 PDFs (`eval/mcu_truth_draft_ai.csv`).
2. Re-read by a second, independent AI agent that never saw system output
   (`eval/mcu_truth_review.md`): 90 rows, 83 confirmed, 1 wrong, 6 uncertain. This led to 7
   corrections: ATmega2560 vmin 1.8 V -> 4.5 V (p410), and 6 rows set to NA (section C).
3. Checked by a human on 25 rows (`data/verify.py`): the 7 corrected rows, plus 18 rows drawn
   at random (`random.Random(7)`) from the rows that have a reference value and a cited page.
   - For the 18 random rows and ATmega2560 vmin, the reference value was checked against its
     cited PDF page.
   - For the 6 rows set to NA, there is no cited page. The decision that the value is
     ambiguous was checked against the relevant PDF content (the supply-rail tables, the
     RP2350A/B GPIO table, the nRF52840 VDD/VDDH limits).
   - Result: 25 correct, 0 wrong, 0 uncertain, and no further corrections to the key
     (`data/verification_log.csv`).

The other 65 rows were not checked by a human. NA rows outside the 7 corrected rows have no
cited page and were not sampled.
