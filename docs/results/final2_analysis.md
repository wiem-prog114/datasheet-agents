# final2_mcu30 analysis (30 microcontrollers, after document correction)

All figures were read from `data/<run>/jobs.sqlite` (opened read-only) and from the
`data/eval_mcu10_*` runner outputs. Nothing was rerun. 9 fields per model.

## How the metrics are calculated

- **`report.md`** (`agents/report.py`):
  - Coverage = non-NA values / **all 30 models**.
  - "WARNING values" = **distinct (model, field) pairs** flagged. Model-level issues are not counted.
- **Dashboard** (`ui/dashboard.py`, `build_quality`):
  - Coverage = non-NA values / **validated models**.
  - Warnings = **issue records**. One value can carry 2 issues.
- **Tokens**: a cached LLM answer keeps the token counts of its original call
  (`adapters/gemini_llm.py`). A run's token total is the sum of tokens recorded for its
  extractions. It is **not** the number of new API tokens that run consumed.
- The non-NA counts before and after validation are identical in all three runs.

## A. Batch comparison

| | baseline_mcu30 | final_mcu30 | final2_mcu30 |
|---|---|---|---|
| Submitted / validated / failed / not found | 30 / 22 / 8 / 0 | 30 / 29 / 1 / 0 | 30 / 29 / 1 / 0 |
| Non-NA values | 106 | 149 | 142 |
| **Coverage over validated models** (validated × 9) | 106/198 = 53.5% | 149/261 = 57.1% | **142/261 = 54.4%** |
| Coverage over all submitted models (30 × 9) | 106/270 = 39.3% | 149/270 = 55.2% | 142/270 = 52.6% |
| Flagged values, WARNING / ERROR (distinct model+field) | 60 / 0 | 76 / 0 | 65 / 0 |
| Validation issue records (all WARNING) | 65 | 81 | 68 |
| - "different values across columns" | 52 | 61 | 51 |
| - "family/ceiling phrasing" ('up to', 'family') | 11 | 18 | 16 |
| - "target model not found in PDF" (model-level) | 2 | 2 | 1 (STM32F030F4P6) |
| Recorded tokens (extraction in + out; search LLM = 0) | 319,081 | 476,141 | 552,308 |
| Average latency (s): search / download / extraction / validation | 1.76 / 15.18 / 55.4 / 0.08 | 1.76 / 7.79 / 73.0 / 0.12 | 0.002 / 4.26 / 72.4 / 0.13 |

Notes:
- `data/baseline_mcu30/report.md` is stale: it was written before the run finished and shows
  8/30 validated. Use the database figures above.
- final2 search and download times come from caches and reused files. The live latency figures
  are final_mcu30's: search 1.76 s, download 7.79 s, extraction 73.0 s, validation 0.12 s.
  final's search figure is identical to baseline's, so it was probably carried over when the
  run was resumed.

### Per-field coverage (non-NA / validated models)

| Field | baseline (/22) | final (/29) | final2 (/29) | final -> final2 |
|---|---|---|---|---|
| architecture | 15 (68.2%) | 20 (69.0%) | 21 (72.4%) | +1 |
| max_clock_mhz | 15 (68.2%) | 21 (72.4%) | 17 (58.6%) | -4 |
| flash_kb | 14 (63.6%) | 19 (65.5%) | 18 (62.1%) | -1 |
| ram_kb | 11 (50.0%) | 15 (51.7%) | 14 (48.3%) | -1 |
| supply_voltage_min_v | 10 (45.5%) | 16 (55.2%) | 15 (51.7%) | -1 |
| supply_voltage_max_v | 10 (45.5%) | 16 (55.2%) | 15 (51.7%) | -1 |
| gpio_count | 14 (63.6%) | 18 (62.1%) | 17 (58.6%) | -1 |
| package | 7 (31.8%) | 10 (34.5%) | 11 (37.9%) | +1 |
| operating_temp_max_c | 10 (45.5%) | 14 (48.3%) | 14 (48.3%) | 0 |

## B. Acquisition (final2)

- **13 automatic, correct document:** ESP32-S3, ESP32-C3, ESP32-C6, ESP32-S2, ESP8266EX, RP2350,
  STM32F103C8, STM32F030F4P6, STM32L053R8, TM4C123GH6PM, nRF52840, LPC1768, XMC4500.
- **16 supplied by hand** (`data/final2_mcu30/manual_models.txt`, 16 unique ids):
  - the 9 from final_mcu30: STM32F407VG, ATmega328P, STM32F446RE, STM32G431KB, STM32H743VI,
    STM32F405RG, PIC16F877A, nRF52832, nRF5340;
  - plus the 7 replaced in final2: RP2040, ATmega2560, MSP430G2553, ATmega168PA, ATtiny85,
    ATSAMD21G18A, PIC18F4550.
  - Two of the 16 **reuse** another model's PDF (same sha256): STM32F405RG uses the STM32F407VG
    PDF, and ATmega168PA uses the ATmega328P family PDF (DS40002061B).
- **1 not acquired:** MSP432P401R (FAILED; 6 candidates: 2 HTTP 403, 2 HTML pages instead of
  PDFs, 1 blocked by robots.txt, 1 server disconnect).
- **20 = 13 + 7** automatic downloads, 7 of which were the wrong or a partial document. "Downloaded"
  does not mean "correct datasheet".
  - This is consistent with the run data: baseline validated 22 models, but 10 of them reused
    PDFs from earlier 10-model experiments. Two of those 10 (STM32F407VG, ATmega328P) are on the
    manual list. For STM32F407VG, the recorded URL is an HTML product page.
  - **Not verifiable from these folders:** the original provenance of the files reused from
    the earlier experiments.
- **Caveat on `final2_acquisition.csv`:** for manual models, `datasheet_url` is the search
  candidate, not where the PDF came from (e.g. PIC16F877A -> a distributor product page).
  Do not cite these URLs as sources.
- **ESP32-S2:** the document is the ESP32-S2-SOLO **module** datasheet (34 p.), not the
  chip datasheet.
- **STM32F030F4P6:** the family datasheet DS9773 does not contain the exact part name
  (model-level warning).

## C. Before/after document correction (final -> final2)

| Model (PDF replaced) | Pages | Non-NA | WARNING issues | Recorded tokens |
|---|---|---|---|---|
| RP2040 | 7 -> 615 | 5 -> 5 | 1 -> 3 | 5,650 -> 20,029 |
| ATmega2560 | 13 -> 436 | 8 -> 6 | 7 -> 3 | 2,561 -> 19,988 |
| MSP430G2553 | 26 -> 87 | 4 -> 1 | 4 -> 0 | 20,391 -> 24,232 |
| ATmega168PA | 1 -> 653 | 9 -> 4 | 8 -> 2 | 3,939 -> 16,886 |
| ATtiny85 | 1 -> 234 | 8 -> 5 | 7 -> 4 | 3,868 -> 15,036 |
| ATSAMD21G18A | 16 -> 1161 | 0 -> 7 | 1 -> 4 | 8,553 -> 15,000 |
| PIC18F4550 | 6 -> 438 | 5 -> 4 | 3 -> 2 | 8,441 -> 18,399 |
| **Total** | | **39 -> 32** | **31 -> 18** | **53,403 -> 129,570** |

- The other 22 validated models have identical values and identical recorded tokens in both
  runs. So the whole difference comes from the 7 replaced models: -7 values and +76,167
  recorded tokens (= 552,308 - 476,141).
- The identical tokens suggest those 22 answers came from the cache. This is inferred: cache
  hits are not logged per call. For the same reason, the fresh API consumption of final2 is
  **not measured**.
- **No accuracy claim.** Lower coverage after replacement does not mean lower accuracy, and
  correct documents do not by themselves prove more correct values. In final, ATmega168PA had
  9/9 values from a 1-page distributor page. These 7 models have no ground truth in the
  30-model runs, so the accuracy effect of the replacement is **not measured**.

## D. Evaluation (10 models x 9 fields = 90 cells; `data/eval_mcu10_*/eval_summary.csv`)

Official runner outputs:

| | draftkey | v2 |
|---|---|---|
| tp / wrong / fn / fp / tn | 30 / 6 / 46 / 3 / 5 | 27 / 6 / 43 / 6 / 8 |
| Precision | 30/39 = 76.9% | 27/39 = 69.2% |
| Recall | 30/82 = 36.6% | 27/76 = 35.5% |
| NA correctness | 5/8 = 62.5% | 8/14 = 57.1% |
| Page accuracy | 20/36 = 55.6% | 17/33 = 51.5% |
| Wrong values (`eval_mismatches.csv` byte-identical in both) | 6 | 6 |
| Warnings | 21 | 21 |

Supplementary scores, calculated by hand on v2 (**not** runner output; see `eval_annex.md`):

| | Precision | Recall | NA correctness |
|---|---|---|---|
| Strict, 6 ambiguous cells excluded | 27/36 = 75.0% | 27/76 = 35.5% | 5/8 = 62.5% |
| Lenient (5 architecture cases accepted), ambiguous excluded | 32/36 = 88.9% | 32/76 = 42.1% | 5/8 = 62.5% |

## Open points (not verifiable from the artifacts)

- The fresh API tokens final2 consumed (cache hits are not logged per call).
- The original provenance of the PDFs reused from the earlier 10-model experiments.
- Why STM32F407VG and ATmega328P were supplied by hand (not recorded).
