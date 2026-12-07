# Independent review — `eval/mcu_truth.csv`

Reviewer: independent (not an author of the reference values). I re-read every cited page
of every PDF in `data/gt_pdfs/` with PyMuPDF; I did not rely on the quotes in
`eval/mcu_truth_checks.md`. Page numbers below are **physical PDF pages (1-based)**.
Quotes are verbatim from the PDF text layer, with table-cell spacing collapsed.
I did not run the pipeline and did not open any `results.csv`, `report.md` or
`data/mcu*` output. `eval/mcu_truth.csv` and `eval/mcu_truth_checks.md` were not edited.

## Counts

| Verdict | Count |
|---|---:|
| CONFIRMED | 83 |
| WRONG | 1 |
| UNCERTAIN | 6 |
| **Total rows** | **90** |

## WRONG rows (1)

| Model | Field | Reference | Correct value | Evidence |
|---|---|---|---|---|
| ATmega2560 | supply_voltage_min_v | 1.8 V (p355) | **4.5 V** (p410) | p410: "16 4.5V - 5.5V ATmega2560-16AU"; p1: "ATmega2560/ATmega2561: • 0 - 16MHz @ 4.5V - 5.5V" |

Why: the exact model is the non-V `ATmega2560`. Its ordering table (p410) and speed
grade (p1, Figure 31-4 on p358) rate it **4.5–5.5 V**. The 1.8 V figure on p355 is the
family-wide DC-characteristics condition line and the rating of the **ATmega2560V**
(V suffix), not of the bare `ATmega2560`.

## UNCERTAIN rows (6)

| Model | Field | Reference | Why uncertain |
|---|---|---|---|
| RP2040 | supply_voltage_min_v | 1.62 V (p599) | No single unqualified VDD rail. 1.62 V is the min of IOVDD **and** VREG_VIN; the digital-core DVDD min is 1.05 V on the same page. |
| RP2040 | supply_voltage_max_v | 3.63 V (p599) | Same rail ambiguity: 3.63 V is IOVDD/VREG_VIN max; DVDD max is 1.16 V. |
| RP2350 | supply_voltage_min_v | 2.7 V (p1342) | 2.7 V is the VREG_VIN min; IOVDD min is 1.62 V and DVDD min is 1.05 V. |
| RP2350 | supply_voltage_max_v | 5.5 V (p1342) | 5.5 V is the VREG_VIN max only; IOVDD max is 3.63 V. |
| RP2350 | gpio_count | 48 (p14) | `RP2350A` has 30 GPIO and `RP2350B` has 48. The bare `RP2350` is the family name; 48 is the B variant only. The reference itself marks `package` NA for the same A/B ambiguity. |
| nRF52840 | supply_voltage_max_v | 5.5 V (p2) | The p2 headline says "1.7 V to 5.5 V supply voltage range", but p971 gives VDD max **3.6 V** and VDDH max 5.5 V. 5.5 V is VDDH, not VDD (the schema says "VDD max"). |

---

## Espressif ESP32-S3 — `Espressif_ESP32-S3.pdf`

| field | reference value | page | verdict | evidence (page + verbatim quote) |
|---|---|---:|---|---|
| architecture | Xtensa dual-core 32-bit LX7 | 3 | CONFIRMED | p3: "Xtensa® dual-core 32-bit LX7 microprocessor" |
| max_clock_mhz | 240 MHz | 3 | CONFIRMED | p3: "Clock speed: up to 240 MHz" |
| flash_kb | 0 KB | 13 | CONFIRMED | p13: "ESP32-S3 — — –40 ∼105 °C" (first dash = In-Package Flash) |
| ram_kb | 512 KB | 4 | CONFIRMED | p4: "SRAM: 512 KB" |
| supply_voltage_min_v | 3.0 V | 64 | CONFIRMED | p64: "VDDA, VDD3P3 Recommended input voltage 3.0 3.3 3.6 V" |
| supply_voltage_max_v | 3.6 V | 64 | CONFIRMED | p64: same row |
| gpio_count | 45 | 1 | CONFIRMED | p1: "45 GPIOs" |
| package | QFN56 | 1 | CONFIRMED | p1: "QFN56 (7×7 mm) Package" |
| operating_temp_max_c | 105 °C | 13 | CONFIRMED | p13: "ESP32-S3 — — –40 ∼105 °C" |

## Espressif ESP32-C3 — `Espressif_ESP32-C3.pdf`

| field | reference value | page | verdict | evidence (page + verbatim quote) |
|---|---|---:|---|---|
| architecture | 32-bit RISC-V single-core | 3 | CONFIRMED | p3: "32-bit RISC-V single-core processor" |
| max_clock_mhz | 160 MHz | 3 | CONFIRMED | p3: "Clock speed: up to 160 MHz" |
| flash_kb | 0 KB | 12 | CONFIRMED | p12, ESP32-C3 row: "–40 ∼105 QFN32 (5*5) 22" (dash = In-Package Flash) |
| ram_kb | 400 KB | 4 | CONFIRMED | p4: "SRAM: 400 KB (16 KB for cache)" |
| supply_voltage_min_v | 3.0 V | 55 | CONFIRMED | p55: "VDDA, VDD3P3, VDD3P3_RTC Recommended input voltage 3.0 3.3 3.6 V" |
| supply_voltage_max_v | 3.6 V | 55 | CONFIRMED | p55: same row |
| gpio_count | 22 | 12 | CONFIRMED | p12, ESP32-C3 row: "–40 ∼105 QFN32 (5*5) 22" |
| package | QFN32 | 12 | CONFIRMED | p12, ESP32-C3 row: "–40 ∼105 QFN32 (5*5) 22" |
| operating_temp_max_c | 105 °C | 12 | CONFIRMED | p12, ESP32-C3 row: "–40 ∼105" |

## Raspberry Pi RP2040 — `Raspberry Pi_RP2040.pdf`

| field | reference value | page | verdict | evidence (page + verbatim quote) |
|---|---|---:|---|---|
| architecture | Dual ARM Cortex-M0+ | 10 | CONFIRMED | p10: "Dual ARM Cortex-M0+ @ 133 MHz" |
| max_clock_mhz | 200 MHz | 11 | CONFIRMED | p11: "up to 133 MHz (or 200 MHz at 1.15 V" |
| flash_kb | 0 KB | 10 | CONFIRMED | p10: "or 0 if no onboard nonvolatile storage"; also "Support for up to 16 MB of off-chip Flash memory" |
| ram_kb | 264 KB | 10 | CONFIRMED | p10: "264 kB on-chip SRAM in six independent banks" |
| supply_voltage_min_v | 1.62 V | 599 | UNCERTAIN | p599: "VREG_VIN Voltage regulator 1.62 1.8 / 3.3 3.63 V"; DVDD 1.05–1.16 V |
| supply_voltage_max_v | 3.63 V | 599 | UNCERTAIN | p599: same row; DVDD max 1.16 V |
| gpio_count | 30 | 10 | CONFIRMED | p10: "30 GPIO pins, 4 of which can be used as analogue inputs" |
| package | QFN56 | 13 | CONFIRMED | p13: "RP2040 Pinout for QFN-56 7×7 mm" |
| operating_temp_max_c | 85 °C | 592 | CONFIRMED | p592: "Ambient Temperature TC −40 85 °C" |

## Raspberry Pi RP2350 — `Raspberry Pi_RP2350.pdf`

| field | reference value | page | verdict | evidence (page + verbatim quote) |
|---|---|---:|---|---|
| architecture | Dual Cortex-M33 or Hazard3 | 14 | CONFIRMED | p14: "Dual Cortex-M33 or Hazard3 processors at 150 MHz" |
| max_clock_mhz | 150 MHz | 14 | CONFIRMED | p14: "Dual Cortex-M33 or Hazard3 processors at 150 MHz" |
| flash_kb | 0 KB | 14 | CONFIRMED | p14: "RP2350A QFN-60 None" (also RP2350B QFN-80 None) |
| ram_kb | 520 KB | 14 | CONFIRMED | p14: "520 kB on-chip SRAM, in 10 independent banks" |
| supply_voltage_min_v | 2.7 V | 1342 | UNCERTAIN | p1342: "VREG_VIN Voltage regulator 2.7 3.3 5.5 V"; IOVDD 1.62–3.63 V |
| supply_voltage_max_v | 5.5 V | 1342 | UNCERTAIN | p1342: same row; IOVDD max 3.63 V |
| gpio_count | 48 | 14 | UNCERTAIN | p14: "RP2350B QFN-80 None 48 8"; RP2350A has 30 |
| package | NA | — | CONFIRMED | p14: "RP2350A QFN-60 … RP2350B QFN-80" (no A/B suffix) |
| operating_temp_max_c | 85 °C | 1337 | CONFIRMED | p1337: "Ambient Temperature TC −40 85 °C" |

## STMicroelectronics STM32F103C8 — `STMicroelectronics_STM32F103C8.pdf`

| field | reference value | page | verdict | evidence (page + verbatim quote) |
|---|---|---:|---|---|
| architecture | Arm Cortex-M3 | 1 | CONFIRMED | p1: "Arm® 32-bit Cortex®-M3 CPU core" |
| max_clock_mhz | 72 MHz | 1 | CONFIRMED | p1: "72 MHz maximum frequency" |
| flash_kb | 64 KB | 104 | CONFIRMED | p104: "8 = 64 Kbytes of Flash memory" |
| ram_kb | 20 KB | 10 | CONFIRMED | p10: "SRAM - Kbytes 20 20 20 20" |
| supply_voltage_min_v | 2.0 V | 10 | CONFIRMED | p10: "Operating voltage 2.0 to 3.6 V" |
| supply_voltage_max_v | 3.6 V | 10 | CONFIRMED | p10: "Operating voltage 2.0 to 3.6 V" |
| gpio_count | 37 | 10 | CONFIRMED | p10: "GPIOs 26 37 51 80" (Cx column) |
| package | NA | — | CONFIRMED | p10: "LQFP48, UFQFPN48" (two packages, no suffix) |
| operating_temp_max_c | NA | — | CONFIRMED | p10: "Ambient temperatures: -40 to +85 °C / -40 to +105 °C" (two grades) |

## STMicroelectronics STM32F407VG — `STMicroelectronics_STM32F407VG.pdf`

| field | reference value | page | verdict | evidence (page + verbatim quote) |
|---|---|---:|---|---|
| architecture | Arm Cortex-M4 | 1 | CONFIRMED | p1: "Arm® 32-bit Cortex®-M4 CPU with FPU" |
| max_clock_mhz | 168 MHz | 1 | CONFIRMED | p1: "frequency up to 168 MHz" |
| flash_kb | 1024 KB | 186 | CONFIRMED | p186: "G = 1024 Kbytes of flash memory" |
| ram_kb | 192 KB | 15 | CONFIRMED | p15: "192(112+16+64)" (System SRAM, includes 64 KB CCM) |
| supply_voltage_min_v | 1.8 V | 1 | CONFIRMED | p1: "1.8 V to 3.6 V application supply and I/Os" |
| supply_voltage_max_v | 3.6 V | 1 | CONFIRMED | p1: "1.8 V to 3.6 V application supply and I/Os" |
| gpio_count | 82 | 16 | CONFIRMED | p16: "GPIOs 51 72 82 114 72 82 114 140" (Vx column) |
| package | LQFP100 | 16 | CONFIRMED | p16: "LQFP100" (Vx column) |
| operating_temp_max_c | NA | — | CONFIRMED | p16: "Ambient temperatures: –40 to +85 °C /–40 to +105 °C" (two grades) |

## Microchip ATmega328P — `Microchip_ATmega328P.pdf`

| field | reference value | page | verdict | evidence (page + verbatim quote) |
|---|---|---:|---|---|
| architecture | 8-bit AVR RISC | 1 | CONFIRMED | p1: "8-bit microcontrollers based on the AVR® enhanced RISC architecture" |
| max_clock_mhz | 20 MHz | 2 | CONFIRMED | p2: "0 - 20MHz @ 4.5 - 5.5V" |
| flash_kb | 32 KB | 16 | CONFIRMED | p16: "ATmega328P 32KBytes 1KBytes 2KBytes" |
| ram_kb | 2 KB | 16 | CONFIRMED | p16: "ATmega328P 32KBytes 1KBytes 2KBytes" |
| supply_voltage_min_v | 1.8 V | 2 | CONFIRMED | p2: "Operating Voltage: 1.8 - 5.5V" |
| supply_voltage_max_v | 5.5 V | 2 | CONFIRMED | p2: "Operating Voltage: 1.8 - 5.5V" |
| gpio_count | 23 | 2 | CONFIRMED | p2: "23 Programmable I/O Lines" |
| package | NA | — | CONFIRMED | p635: "ATmega328P-AU … ATmega328P-MMH … ATmega328P-MU … ATmega328P-PU" (several packages) |
| operating_temp_max_c | 85 °C | 2 | CONFIRMED | p2: "Temperature Range: -40°C to 85°C" (note: -AN/-MN/-PN are 105 °C, p635) |

## Microchip ATmega2560 — `Microchip_ATmega2560.pdf`

| field | reference value | page | verdict | evidence (page + verbatim quote) |
|---|---|---:|---|---|
| architecture | 8-bit AVR RISC | 5 | CONFIRMED | p5: "8-bit microcontroller based on the AVR enhanced RISC architecture" |
| max_clock_mhz | 16 MHz | 1 | CONFIRMED | p1: "ATmega2560/ATmega2561: • 0 - 16MHz @ 4.5V - 5.5V" |
| flash_kb | 256 KB | 7 | CONFIRMED | p7: "ATmega2560 256KB 4KB 8KB 86" |
| ram_kb | 8 KB | 7 | CONFIRMED | p7: "ATmega2560 256KB 4KB 8KB 86" |
| supply_voltage_min_v | 1.8 V | 355 | **WRONG** | p410: "16 4.5V - 5.5V ATmega2560-16AU"; correct value **4.5 V** |
| supply_voltage_max_v | 5.5 V | 355 | CONFIRMED | p355: "TA = -40C to 85C, VCC = 1.8V to 5.5V" |
| gpio_count | 86 | 7 | CONFIRMED | p7: "ATmega2560 256KB 4KB 8KB 86" |
| package | NA | — | CONFIRMED | p410: "ATmega2560-16AU … ATmega2560-16CU" (TQFP vs CBGA) |
| operating_temp_max_c | 85 °C | 1 | CONFIRMED | p1: "-40C to 85C Industrial" |

## Nordic Semiconductor nRF52840 — `Nordic Semiconductor_nRF52840.pdf`

| field | reference value | page | verdict | evidence (page + verbatim quote) |
|---|---|---:|---|---|
| architecture | Arm Cortex-M4 | 2 | CONFIRMED | p2: "Arm® Cortex®-M4 32-bit processor with FPU, 64 MHz" |
| max_clock_mhz | 64 MHz | 2 | CONFIRMED | p2: "Arm® Cortex®-M4 32-bit processor with FPU, 64 MHz" |
| flash_kb | 1024 KB | 2 | CONFIRMED | p2: "1 MB flash and 256 kB RAM" (1 MB = 1024 KB) |
| ram_kb | 256 KB | 2 | CONFIRMED | p2: "1 MB flash and 256 kB RAM" |
| supply_voltage_min_v | 1.7 V | 2 | CONFIRMED | p2: "1.7 V to 5.5 V supply voltage range"; p971 VDD min 1.7 V |
| supply_voltage_max_v | 5.5 V | 2 | UNCERTAIN | p2 headline; p971: VDD 1.7–3.6 V, VDDH 2.5–5.5 V |
| gpio_count | 48 | 2 | CONFIRMED | p2: "48 general purpose I/O pins" |
| package | NA | — | CONFIRMED | p2: "aQFN73 … QFN48 … WLCSP" (three package variants) |
| operating_temp_max_c | 85 °C | 971 | CONFIRMED | p971: "TA Operating temperature -40 25 85 °C" |

## Texas Instruments MSP430G2553 — `Texas Instruments_MSP430G2553.pdf`

| field | reference value | page | verdict | evidence (page + verbatim quote) |
|---|---|---:|---|---|
| architecture | 16-bit RISC | 9 | CONFIRMED | p9: "The MSP430 CPU has a 16-bit RISC architecture" |
| max_clock_mhz | 16 MHz | 21 | CONFIRMED | p21: "VCC = 3.3 V … 16" (maximum MCLK frequency) |
| flash_kb | 16 KB | 2 | CONFIRMED | p2: "16 512" (Flash KB / RAM B for MSP430G2553) |
| ram_kb | 0.5 KB | 2 | CONFIRMED | p2: "16 512" (512 B = 0.5 KB) |
| supply_voltage_min_v | 1.8 V | 21 | CONFIRMED | p21: "During program execution 1.8 3.6" |
| supply_voltage_max_v | 3.6 V | 21 | CONFIRMED | p21: "During program execution 1.8 3.6" |
| gpio_count | 24 | 2 | CONFIRMED | p2: "MSP430G2553IRHB32 24 32-QFN" |
| package | NA | — | CONFIRMED | p2: "32-QFN … 28-TSSOP … 20-TSSOP … 20-PDIP" (four packages) |
| operating_temp_max_c | 85 °C | 21 | CONFIRMED | p21: "Operating free-air temperature I version –40 85 °C" |

---

## Summary

- **83 CONFIRMED / 1 WRONG / 6 UNCERTAIN** out of 90 rows.
- **The only clear value error is `ATmega2560` / `supply_voltage_min_v`:** the reference
  gives 1.8 V, but the non-V `ATmega2560` is rated **4.5–5.5 V** (p410 ordering table,
  p1 speed grade, p358 Figure 31-4). 1.8 V belongs to the `ATmega2560V` (V suffix) and
  to the family-wide DC-condition line on p355.
- **The six UNCERTAIN rows are rail/variant ambiguities, not invented values:**
  - RP2040 and RP2350 have several supply rails (IOVDD, DVDD, VREG_VIN), so a single
    `supply_voltage_min_v` / `supply_voltage_max_v` is not well defined. RP2040's
    1.62/3.63 V is correct for IOVDD and VREG_VIN; RP2350's 2.7/5.5 V is correct for
    VREG_VIN only.
  - RP2350's `gpio_count = 48` is the RP2350B figure; RP2350A has 30. The bare
    `RP2350` does not select A or B, which is also why `package = NA` is right.
  - nRF52840's 5.5 V is the VDDH maximum; VDD max is 3.6 V (p971). The p2 headline
    "1.7 V to 5.5 V supply voltage range" is what the reference followed.
- **All 10 PDFs are the correct datasheet for the named model.** Seven are family
  datasheets that include the exact model (`ESP32-S3`/`ESP32-C3` series, `STM32F103x8`,
  `STM32F405xx/STM32F407xx`, `ATmega48A…328/P`, `ATmega640/V…2560/V`,
  `MSP430G2x53/G2x13`); three are exact-model documents (`RP2040`, `RP2350`,
  `nRF52840`). No PDF is the datasheet of a different part.
- **NA rows are justified:** the missing package fields (STM32F103C8, STM32F407VG,
  ATmega328P, ATmega2560, nRF52840, MSP430G2553, RP2350) each correspond to several
  packages/ordering codes with no suffix in the bare model name; the missing
  temperature fields (STM32F103C8, STM32F407VG) correspond to two temperature grades
  (85 °C and 105 °C) with no grade in the bare model name.
- **Architecture/package wording** is the datasheet's short core/package name. The
  only differences from the schema's examples are format-only (`Arm` vs `ARM`,
  `QFN-56` vs `QFN56`), which `docs/evaluation.md` normalizes.
