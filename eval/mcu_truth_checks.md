# MCU manual reference

`Fichier` is relative to `data/gt_pdfs` (the runner's `--pdf-dir`). Page numbers are **physical PDF pages**, starting at 1; for Raspberry Pi they are one greater than the printed footer. Quotes retain the datasheet wording; table cell spacing is collapsed. Memory is in binary KB (1024 bytes). `0 KB` means the chip is documented as having no embedded flash, not that the value is unknown.

## ESP32-S3

[Espressif datasheet](https://www.espressif.com/sites/default/files/documentation/esp32-s3_datasheet_en.pdf). Table 1-1: bare `ESP32-S3` row, not an R/F suffix or a module. SRAM is the vendor's main SRAM figure, excluding separately listed RTC memory.

| Field | Value | PDF page | Evidence |
|---|---|---:|---|
| architecture | Xtensa dual-core 32-bit LX7 | 3 | “Xtensa® dual-core 32-bit LX7 microprocessor” |
| max_clock_mhz | 240 | 3 | “Clock speed: up to 240 MHz” |
| flash_kb | 0 | 13 | “ESP32-S3 — — –40 ∼105 °C”; first dash is In-Package Flash. |
| ram_kb | 512 | 4 | “SRAM: 512 KB” |
| supply_voltage_min_v | 3.0 | 64 | “VDDA, VDD3P3 Recommended input voltage 3.0 3.3 3.6 V” |
| supply_voltage_max_v | 3.6 | 64 | “VDDA, VDD3P3 Recommended input voltage 3.0 3.3 3.6 V” |
| gpio_count | 45 | 1 | “45 GPIOs” |
| package | QFN56 | 1 | “QFN56 (7×7 mm) Package” |
| operating_temp_max_c | 105 | 13 | “ESP32-S3 — — –40 ∼105 °C” |

## ESP32-C3

[Espressif datasheet](https://www.espressif.com/sites/default/files/documentation/esp32-c3_datasheet_en.pdf). Table 1-1: unsuffixed `ESP32-C3` row. GPIO is the chip pin count, before allocating pins to off-chip flash.

| Field | Value | PDF page | Evidence |
|---|---|---:|---|
| architecture | 32-bit RISC-V single-core | 3 | “32-bit RISC-V single-core processor” |
| max_clock_mhz | 160 | 3 | “Clock speed: up to 160 MHz” |
| flash_kb | 0 | 12 | “ESP32-C3 — –40 ∼105”; dash in In-Package Flash column. |
| ram_kb | 400 | 4 | “SRAM: 400 KB (16 KB for cache)”; RTC SRAM listed separately. |
| supply_voltage_min_v | 3.0 | 55 | “VDDA, VDD3P3, VDD3P3_RTC Recommended input voltage 3.0 3.3 3.6 V” |
| supply_voltage_max_v | 3.6 | 55 | “VDDA, VDD3P3, VDD3P3_RTC Recommended input voltage 3.0 3.3 3.6 V” |
| gpio_count | 22 | 12 | “ESP32-C3 — –40 ∼105 QFN32 (5*5) 22” |
| package | QFN32 | 12 | “ESP32-C3 — –40 ∼105 QFN32 (5*5) 22” |
| operating_temp_max_c | 105 | 12 | “ESP32-C3 — –40 ∼105”; Ambient Temp. (°C) column. |

## RP2040

[Raspberry Pi datasheet](https://datasheets.raspberrypi.com/rp2040/rp2040-datasheet.pdf). Bare RP2040, not the Pico board. **CHECK** both supply fields: there is no unqualified VDD rail. The values below use the input to the on-chip regulator; digital-core DVDD is separately specified at 1.05–1.16 V on the same page.

| Field | Value | PDF page | Evidence |
|---|---|---:|---|
| architecture | Dual ARM Cortex-M0+ | 10 | “Dual ARM Cortex-M0+ @ 133 MHz” |
| max_clock_mhz | 200 | 11 | “up to 133 MHz (or 200 MHz at 1.15 V” |
| flash_kb | 0 | 10 | “or 0 if no onboard nonvolatile storage”; fourth digit of RP2040. |
| ram_kb | 264 | 10 | “264 kB on-chip SRAM in six independent banks” |
| supply_voltage_min_v | 1.62 | 599 | **CHECK** “VREG_VIN Voltage regulator 1.62 1.8 / 3.3 3.63 V” |
| supply_voltage_max_v | 3.63 | 599 | **CHECK** “VREG_VIN Voltage regulator 1.62 1.8 / 3.3 3.63 V” |
| gpio_count | 30 | 10 | “30 GPIO pins, 4 of which can be used as analogue inputs” |
| package | QFN56 | 13 | “RP2040 Pinout for QFN-56 7×7 mm” |
| operating_temp_max_c | 85 | 592 | “TC −40 85 °C”, Table 645, Ambient Temperature. |

## RP2350

[Raspberry Pi datasheet](https://datasheets.raspberrypi.com/rp2350/rp2350-datasheet.pdf). Table 1: RP2350A and RP2350B rows; RP2354 parts are excluded. **CHECK** supply as for RP2040: VREG_VIN, IOVDD, DVDD and VREG_AVDD have different limits; 5.5 V is for VREG_VIN only.

| Field | Value | PDF page | Evidence |
|---|---|---:|---|
| architecture | Dual Cortex-M33 or Hazard3 | 14 | “Dual Cortex-M33 or Hazard3 processors at 150 MHz” |
| max_clock_mhz | 150 | 14 | “Dual Cortex-M33 or Hazard3 processors at 150 MHz” |
| flash_kb | 0 | 14 | “RP2350A QFN-60 None” and “RP2350B QFN-80 None” |
| ram_kb | 520 | 14 | “520 kB on-chip SRAM, in 10 independent banks” |
| supply_voltage_min_v | 2.7 | 1342 | **CHECK** “VREG_VIN Voltage regulator 2.7 3.3 5.5 V” |
| supply_voltage_max_v | 5.5 | 1342 | **CHECK** “VREG_VIN Voltage regulator 2.7 3.3 5.5 V” |
| gpio_count | 48 | 14 | “RP2350B QFN-80 None 48 8”; maximum across both rows; A has 30. |
| package | NA | 14 | **CHECK** “RP2350A QFN-60” and “RP2350B QFN-80”; no A/B suffix to select one. |
| operating_temp_max_c | 85 | 1337 | “Ambient TC −40 85 °C”, Table 1682. |

## STM32F103C8

[ST datasheet DS5319 Rev 20](https://www.st.com/resource/en/datasheet/stm32f103c8.pdf). Table 2, second device group `STM32F103Cx`; `C` selects 48 pins and `8` selects 64 KB. Neither the package letter nor the temperature digit follows `C8` in the model list.

| Field | Value | PDF page | Evidence |
|---|---|---:|---|
| architecture | Arm Cortex-M3 | 1 | “Arm® 32-bit Cortex®-M3 CPU core” |
| max_clock_mhz | 72 | 1 | “72 MHz maximum frequency” |
| flash_kb | 64 | 104 | “8 = 64 Kbytes of Flash memory” |
| ram_kb | 20 | 10 | “SRAM - Kbytes 20 20 20 20”; Cx column. |
| supply_voltage_min_v | 2.0 | 10 | “Operating voltage 2.0 to 3.6 V” |
| supply_voltage_max_v | 3.6 | 10 | “Operating voltage 2.0 to 3.6 V” |
| gpio_count | 37 | 10 | “GPIOs 26 37 51 80”; second group, Cx. |
| package | NA | 10 | **CHECK** “LQFP48” and “UFQFPN48” in Cx column; pin count alone does not select one. |
| operating_temp_max_c | NA | 104 | **CHECK** “6 = Industrial temperature range, –40 to 85 °C”; “7 = Industrial temperature range, –40 to 105 °C”. Junction limits also depend on grade (p. 38). |

## STM32F407VG

[ST datasheet DS8626 Rev 12](https://www.st.com/resource/en/datasheet/stm32f407vg.pdf). Table 2 spans pp. 15–16 and is printed sideways: use `STM32F407Vx` and the `G` flash-density subcolumn. LQFP100 is the sole package in this device column.

| Field | Value | PDF page | Evidence |
|---|---|---:|---|
| architecture | Arm Cortex-M4 | 1 | “Arm® 32-bit Cortex®-M4 CPU with FPU” |
| max_clock_mhz | 168 | 1 | “frequency up to 168 MHz” |
| flash_kb | 1024 | 186 | “G = 1024 Kbytes of flash memory” |
| ram_kb | 192 | 15 | “192(112+16+64)”; System memory, SRAM in Kbytes. Includes CCM; backup memory is a separate 4 KB row. |
| supply_voltage_min_v | 1.8 | 1 | “1.8 V to 3.6 V application supply and I/Os”. The conditional 1.7 V needs internal reset OFF (p. 82); p. 27 explicitly excludes LQFP100 from that mode. |
| supply_voltage_max_v | 3.6 | 1 | “1.8 V to 3.6 V application supply and I/Os” |
| gpio_count | 82 | 16 | “82” in I/O ports row under “STM32F407Vx”. |
| package | LQFP100 | 16 | “LQFP100” in Packages row under “STM32F407Vx”. |
| operating_temp_max_c | NA | 82 | **CHECK** “6 suffix version” and “7 suffix version”; junction maxima “105” and “125” respectively. Ambient limits also vary with grade and dissipation. |

## MSP430G2553

[Texas Instruments datasheet](https://www.ti.com/lit/ds/symlink/msp430g2553.pdf). Table 1: four MSP430G2553 device rows at the top, with shared Flash/RAM cells. GPIO is the maximum over the four package rows.

| Field | Value | PDF page | Evidence |
|---|---|---:|---|
| architecture | 16-bit RISC | 9 | “The MSP430 CPU has a 16-bit RISC architecture” |
| max_clock_mhz | 16 | 21 | “Processor frequency (maximum MCLK frequency)”; “16 MHz” at 3.3 V. |
| flash_kb | 16 | 2 | “16 512”; Flash (KB), RAM (B) cells for MSP430G2553. |
| ram_kb | 0.5 | 2 | “16 512”; RAM (B) = 512 bytes ÷ 1024. |
| supply_voltage_min_v | 1.8 | 21 | “During program execution 1.8 3.6”; not the flash-programming minimum. |
| supply_voltage_max_v | 3.6 | 21 | “During program execution 1.8 3.6” |
| gpio_count | 24 | 2 | “MSP430G2553IRHB32 24 32-QFN” |
| package | NA | 2 | **CHECK** “32-QFN”, “28-TSSOP”, “20-TSSOP”, “20-PDIP”; no ordering suffix. |
| operating_temp_max_c | 85 | 21 | “Operating free-air temperature I version –40 85 °C” |

## ATmega328P

[Microchip product documents](https://www.microchip.com/en-us/product/atmega328p), data sheet DS40002061B. The document covers ATmega48A/PA/88A/PA/168A/PA/328/P; values below are the base `ATmega328P` row of Table 2-1. The bare model name does not select an ordering suffix.

| Field | Value | PDF page | Evidence |
|---|---|---:|---|
| architecture | 8-bit AVR RISC | 1 | “8-bit microcontrollers based on the AVR® enhanced RISC architecture” |
| max_clock_mhz | 20 | 2 | “0 - 20MHz @ 4.5 - 5.5V” |
| flash_kb | 32 | 16 | “ATmega328P 32KBytes 1KBytes 2KBytes”; Table 2-1, Flash column. |
| ram_kb | 2 | 16 | “ATmega328P 32KBytes 1KBytes 2KBytes”; Table 2-1, RAM column. |
| supply_voltage_min_v | 1.8 | 2 | “Operating Voltage: 1.8 - 5.5V” |
| supply_voltage_max_v | 5.5 | 2 | “Operating Voltage: 1.8 - 5.5V” |
| gpio_count | 23 | 2 | “23 Programmable I/O Lines” |
| package | NA | 635 | **CHECK** ordering codes: `-AU` 32A TQFP, `-MMH` 28M1 VQFN, `-MU` 32M1-A VQFN, `-PU` 28P3 SPDIP. The model name does not choose one. |
| operating_temp_max_c | 85 | 2 | “Temperature Range: -40°C to 85°C”; the `-AN`/`-MN`/`-PN` ordering codes are rated to 105 °C (p. 635). |

## ATmega2560

[Microchip data sheet DS40002211A](https://ww1.microchip.com/downloads/en/DeviceDoc/ATmega640-1280-1281-2560-2561-Datasheet-DS40002211A.pdf). The document covers ATmega640/1280/1281/2560/2561; values below are the `ATmega2560` row of Table 2-1.

| Field | Value | PDF page | Evidence |
|---|---|---:|---|
| architecture | 8-bit AVR RISC | 5 | “low-power CMOS 8-bit microcontroller based on the AVR enhanced RISC architecture” |
| max_clock_mhz | 16 | 1 | “ATmega2560/ATmega2561: • 0 - 16MHz @ 4.5V - 5.5V” |
| flash_kb | 256 | 7 | “ATmega2560 256KB 4KB 8KB 86”; Table 2-1, Flash column. |
| ram_kb | 8 | 7 | “ATmega2560 256KB 4KB 8KB 86”; Table 2-1, RAM column. |
| supply_voltage_min_v | 1.8 | 355 | “TA = -40C to 85C, VCC = 1.8V to 5.5V (unless otherwise noted)”; full 16 MHz needs 4.5–5.5 V (p. 358). |
| supply_voltage_max_v | 5.5 | 355 | Same DC-characteristics condition line. |
| gpio_count | 86 | 7 | “ATmega2560 256KB 4KB 8KB 86”; Table 2-1, General Purpose I/O pins column. |
| package | NA | 410 | **CHECK** ordering codes: `100A` 100-lead TQFP and `100C1` 100-ball CBGA. Both are 100-pin but different package types; the model name does not choose one. |
| operating_temp_max_c | 85 | 1 | “-40C to 85C Industrial” |

## nRF52840

[Nordic Product Specification v1.11](https://docs-be.nordicsemi.com/bundle/ps_nrf52840/attach/nRF52840_PS_v1.11.pdf). Values come from the feature list; the recommended-operating-conditions table is on p. 971.

| Field | Value | PDF page | Evidence |
|---|---|---:|---|
| architecture | Arm Cortex-M4 | 2 | “Arm® Cortex®-M4 32-bit processor with FPU, 64 MHz” |
| max_clock_mhz | 64 | 2 | “Arm® Cortex®-M4 32-bit processor with FPU, 64 MHz” |
| flash_kb | 1024 | 2 | “1 MB flash and 256 kB RAM”; 1 MB = 1024 KB. |
| ram_kb | 256 | 2 | “1 MB flash and 256 kB RAM” |
| supply_voltage_min_v | 1.7 | 2 | **CHECK** “1.7 V to 5.5 V supply voltage range”; p. 971 gives VDD 1.7–3.6 V and VDDH 2.5–5.5 V. |
| supply_voltage_max_v | 5.5 | 2 | **CHECK** same headline range; 5.5 V applies to VDDH, not VDD. |
| gpio_count | 48 | 2 | “48 general purpose I/O pins” |
| package | NA | 2 | **CHECK** “aQFN73™ package, 7 x 7 mm”, “QFN48 package, 6 x 6 mm”, “WLCSP package, 3.544 x 3.607 mm”. The model name does not choose one. |
| operating_temp_max_c | 85 | 971 | “TA Operating temperature -40 25 85 °C”, Table 100; TJ maximum is 90 °C on the same table. |
