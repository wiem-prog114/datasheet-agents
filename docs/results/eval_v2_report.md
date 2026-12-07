# Evaluation Report

- **Models:** 10 total (10 OK, 0 FAILED)
- **Cache:** 0 uncached, 10 cached (cached runs excluded from real latency and token cost)
- **LLM model(s):** gemini-3.1-flash-lite
- **Real tokens (uncached):** in=0, out=0
- **Real latency (uncached):** total=0.00s, avg=N/A (all cached)

## Field & Overall Metrics

| Field | Support | Precision | Recall | NA Correctness | Page Accuracy | Wrong Values | Warnings |
|---|---:|---:|---:|---:|---:|---:|---:|
| architecture | 10 | 16.7% | 10.0% | N/A | 16.7% | 5 | 1 |
| max_clock_mhz | 10 | 100.0% | 30.0% | N/A | 66.7% | 0 | 3 |
| flash_kb | 10 | 100.0% | 50.0% | N/A | 40.0% | 0 | 5 |
| ram_kb | 10 | 100.0% | 40.0% | N/A | 50.0% | 0 | 1 |
| supply_voltage_min_v | 10 | 75.0% | 37.5% | 50.0% | 66.7% | 0 | 2 |
| supply_voltage_max_v | 10 | 50.0% | 28.6% | 33.3% | 50.0% | 0 | 2 |
| gpio_count | 10 | 80.0% | 44.4% | 100.0% | 60.0% | 1 | 1 |
| package | 10 | 50.0% | 50.0% | 66.7% | 50.0% | 0 | 0 |
| operating_temp_max_c | 10 | 75.0% | 37.5% | 50.0% | 100.0% | 0 | 4 |
| OVERALL | 90 | 69.2% | 35.5% | 57.1% | 51.5% | 6 | 21 |

## Per-Model Results

| Model ID | Status | Cached | LLM | Real Tokens (in/out) | Real Latency | Wrong | Page Acc | Warnings |
|---|---|---|---|---:|---:|---:|---:|---:|
| espressif__esp32-s3 | OK | True | gemini-3.1-flash-lite | cached (0) | cached (N/A) | 1 | 50.0% | 3 |
| espressif__esp32-c3 | OK | True | gemini-3.1-flash-lite | cached (0) | cached (N/A) | 1 | 0.0% | 0 |
| raspberry-pi__rp2040 | OK | True | gemini-3.1-flash-lite | cached (0) | cached (N/A) | 2 | 33.3% | 3 |
| raspberry-pi__rp2350 | OK | True | gemini-3.1-flash-lite | cached (0) | cached (N/A) | 0 | N/A | 0 |
| stmicroelectronics__stm32f103c8 | OK | True | gemini-3.1-flash-lite | cached (0) | cached (N/A) | 0 | 40.0% | 3 |
| stmicroelectronics__stm32f407vg | OK | True | gemini-3.1-flash-lite | cached (0) | cached (N/A) | 0 | 75.0% | 3 |
| microchip__atmega328p | OK | True | gemini-3.1-flash-lite | cached (0) | cached (N/A) | 1 | 100.0% | 2 |
| microchip__atmega2560 | OK | True | gemini-3.1-flash-lite | cached (0) | cached (N/A) | 1 | 20.0% | 3 |
| nordic-semiconductor__nrf52840 | OK | True | gemini-3.1-flash-lite | cached (0) | cached (N/A) | 0 | 100.0% | 2 |
| texas-instruments__msp430g2553 | OK | True | gemini-3.1-flash-lite | cached (0) | cached (N/A) | 0 | 0.0% | 2 |

## Mismatches (Wrong Values)

| Model ID | Field | Expected | Predicted | Expected Page | Predicted Page |
|---|---|---|---|---:|---:|
| espressif__esp32-s3 | architecture | Xtensa dual-core 32-bit LX7 | Xtensa 32-bit LX7 | 3 | 1 |
| espressif__esp32-c3 | architecture | 32-bit RISC-V single-core | RISC-V 32-bit | 3 | 2 |
| raspberry-pi__rp2040 | architecture | Dual ARM Cortex-M0+ | ARM Cortex-M0+ | 10 | 27 |
| raspberry-pi__rp2040 | gpio_count | 30 | 36 | 10 | 27 |
| microchip__atmega328p | architecture | 8-bit AVR RISC | AVR | 1 | 1 |
| microchip__atmega2560 | architecture | 8-bit AVR RISC | AVR | 5 | 1 |

## OCR Warnings

- **texas-instruments__msp430g2553** (`Texas Instruments_MSP430G2553.pdf`): page 85 has no text layer and OCR is unavailable; NA values may reflect unreadable scanned content; page 86 has no text layer and OCR is unavailable; NA values may reflect unreadable scanned content

## Page Selection (Long Datasheets)

- **espressif__esp32-s3** (`Espressif_ESP32-S3.pdf`): sent pages [1, 2, 13, 20, 29, 38, 39, 43, 64, 65, 66, 68, 69, 70, 72] (15/87); NA values may be due to skipped pages
- **espressif__esp32-c3** (`Espressif_ESP32-C3.pdf`): sent pages [1, 2, 13, 17, 19, 26, 30, 39, 55, 56, 57, 58, 59, 60, 62] (15/78); NA values may be due to skipped pages
- **raspberry-pi__rp2040** (`Raspberry Pi_RP2040.pdf`): sent pages [1, 2, 27, 156, 306, 350, 352, 435, 436, 536, 537, 591, 592, 599, 605] (15/615); NA values may be due to skipped pages
- **raspberry-pi__rp2350** (`Raspberry Pi_RP2350.pdf`): sent pages [1, 2, 268, 269, 405, 902, 903, 969, 970, 1112, 1113, 1117, 1118, 1146, 1350] (15/1371); NA values may be due to skipped pages
- **stmicroelectronics__stm32f103c8** (`STMicroelectronics_STM32F103C8.pdf`): sent pages [1, 2, 10, 11, 15, 37, 38, 39, 40, 50, 56, 57, 64, 74, 107] (15/114); NA values may be due to skipped pages
- **stmicroelectronics__stm32f407vg** (`STMicroelectronics_STM32F407VG.pdf`): sent pages [1, 2, 14, 16, 25, 81, 82, 86, 101, 105, 112, 118, 131, 141, 162] (15/206); NA values may be due to skipped pages
- **microchip__atmega328p** (`Microchip_ATmega328P.pdf`): sent pages [1, 2, 16, 43, 100, 129, 193, 228, 267, 280, 281, 286, 294, 641, 648] (15/653); NA values may be due to skipped pages
- **microchip__atmega2560** (`Microchip_ATmega2560.pdf`): sent pages [1, 2, 16, 45, 96, 97, 98, 99, 142, 216, 253, 317, 322, 328, 361] (15/436); NA values may be due to skipped pages
- **nordic-semiconductor__nrf52840** (`Nordic Semiconductor_nRF52840.pdf`): sent pages [1, 2, 24, 25, 47, 91, 171, 325, 462, 494, 618, 651, 682, 866, 867] (15/980); NA values may be due to skipped pages
- **texas-instruments__msp430g2553** (`Texas Instruments_MSP430G2553.pdf`): sent pages [1, 2, 21, 22, 23, 24, 25, 26, 31, 32, 36, 39, 40, 41, 68] (15/87); NA values may be due to skipped pages
