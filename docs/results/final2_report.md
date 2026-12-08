# Batch quality report

Success: 29/30 validated (96.7%). WARNING values: 65; ERROR values: 0. Total tokens: 552308

## Jobs by status

- PENDING: 0
- SEARCHED: 0
- DOWNLOADED: 0
- EXTRACTED: 0
- VALIDATED: 29
- FAILED: 1
- NOT_FOUND: 0

## FAILED models

- texas-instruments__msp432p401r: download: https://datasheet.lcsc.com/lcsc/Texas-Instruments-TI-MSP432P401RIRGCT_C201684.pdf: not a PDF: HTML page (login/captcha?) | https://www.farnell.com/datasheets/2552017.pdf: RemoteProtocolError: Server disconnected without sending a response. | https://www.digikey.com/en/products/detail/texas-instruments/MSP-EXP432P401R/5170609: HTTP 403 | https://datasheet.octopart.com/MSP432P401RIPZR-Texas-Instruments-datasheet-140571566.pdf: disallowed by robots.txt | https://www.alldatasheet.com/datasheet-pdf/pdf/799016/TI1/MSP432P401R.html: HTTP 403 | https://www.radiolocman.com/datasheet/data.html?di=245617&%2FMSP432P401RIZXH=: not a PDF: HTML page (login/captcha?)

## NOT_FOUND models

None.

## Field coverage (non-NA / all models)

- architecture: 21/30 (70.0%)
- flash_kb: 18/30 (60.0%)
- gpio_count: 17/30 (56.7%)
- max_clock_mhz: 17/30 (56.7%)
- operating_temp_max_c: 14/30 (46.7%)
- package: 11/30 (36.7%)
- ram_kb: 14/30 (46.7%)
- supply_voltage_max_v: 15/30 (50.0%)
- supply_voltage_min_v: 15/30 (50.0%)

## Validation issues

- WARNING — espressif__esp32-s3 (max_clock_mhz): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — espressif__esp32-s3 (max_clock_mhz): quote contains family/ceiling phrasing ('up to'); verify value applies to target model
- WARNING — espressif__esp32-s3 (operating_temp_max_c): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — raspberry-pi__rp2040 (supply_voltage_min_v): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — raspberry-pi__rp2040 (supply_voltage_max_v): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — raspberry-pi__rp2040 (operating_temp_max_c): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — stmicroelectronics__stm32f103c8 (flash_kb): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — stmicroelectronics__stm32f103c8 (supply_voltage_min_v): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — stmicroelectronics__stm32f103c8 (supply_voltage_max_v): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — stmicroelectronics__stm32f407vg (max_clock_mhz): quote contains family/ceiling phrasing ('up to'); verify value applies to target model
- WARNING — stmicroelectronics__stm32f407vg (flash_kb): quote contains family/ceiling phrasing ('up to'); verify value applies to target model
- WARNING — stmicroelectronics__stm32f407vg (operating_temp_max_c): quote contains family/ceiling phrasing ('family'); verify value applies to target model
- WARNING — microchip__atmega328p (architecture): quote contains family/ceiling phrasing ('family'); verify value applies to target model
- WARNING — microchip__atmega328p (flash_kb): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — microchip__atmega2560 (flash_kb): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — microchip__atmega2560 (gpio_count): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — microchip__atmega2560 (operating_temp_max_c): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — nordic-semiconductor__nrf52840 (flash_kb): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — nordic-semiconductor__nrf52840 (ram_kb): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — microchip__atmega168pa (architecture): quote contains family/ceiling phrasing ('family'); verify value applies to target model
- WARNING — microchip__atmega168pa (flash_kb): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — microchip__attiny85 (max_clock_mhz): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — microchip__attiny85 (flash_kb): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — microchip__attiny85 (supply_voltage_min_v): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — microchip__attiny85 (supply_voltage_max_v): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — microchip__pic16f877a (supply_voltage_min_v): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — microchip__pic16f877a (supply_voltage_max_v): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — microchip__pic16f877a (package): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — microchip__pic18f4550 (flash_kb): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — microchip__pic18f4550 (gpio_count): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — microchip__atsamd21g18a (flash_kb): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — microchip__atsamd21g18a (ram_kb): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — microchip__atsamd21g18a (gpio_count): quote contains family/ceiling phrasing ('up to'); verify value applies to target model
- WARNING — microchip__atsamd21g18a (operating_temp_max_c): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — stmicroelectronics__stm32f030f4p6 (model-level): target model tokens not found in PDF: ['STM32F030F4P6']
- WARNING — stmicroelectronics__stm32g431kb (flash_kb): quote contains family/ceiling phrasing ('up to'); verify value applies to target model
- WARNING — stmicroelectronics__stm32g431kb (package): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — stmicroelectronics__stm32g431kb (operating_temp_max_c): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — stmicroelectronics__stm32h743vi (max_clock_mhz): quote contains family/ceiling phrasing ('up to'); verify value applies to target model
- WARNING — stmicroelectronics__stm32h743vi (flash_kb): quote contains family/ceiling phrasing ('up to'); verify value applies to target model
- WARNING — stmicroelectronics__stm32h743vi (ram_kb): quote contains family/ceiling phrasing ('up to'); verify value applies to target model
- WARNING — stmicroelectronics__stm32h743vi (gpio_count): quote contains family/ceiling phrasing ('up to'); verify value applies to target model
- WARNING — stmicroelectronics__stm32f405rg (max_clock_mhz): quote contains family/ceiling phrasing ('up to'); verify value applies to target model
- WARNING — stmicroelectronics__stm32f405rg (flash_kb): quote contains family/ceiling phrasing ('up to'); verify value applies to target model
- WARNING — stmicroelectronics__stm32f405rg (gpio_count): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — stmicroelectronics__stm32f405rg (package): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — texas-instruments__tm4c123gh6pm (max_clock_mhz): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — nordic-semiconductor__nrf52832 (flash_kb): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — nordic-semiconductor__nrf52832 (ram_kb): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — espressif__esp8266ex (max_clock_mhz): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — espressif__esp8266ex (supply_voltage_min_v): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — espressif__esp8266ex (supply_voltage_max_v): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — espressif__esp8266ex (gpio_count): quote contains family/ceiling phrasing ('up to'); verify value applies to target model
- WARNING — espressif__esp32-s2 (max_clock_mhz): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — espressif__esp32-s2 (max_clock_mhz): quote contains family/ceiling phrasing ('up to'); verify value applies to target model
- WARNING — espressif__esp32-s2 (supply_voltage_min_v): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — espressif__esp32-s2 (supply_voltage_max_v): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — espressif__esp32-c6 (max_clock_mhz): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — espressif__esp32-c6 (supply_voltage_min_v): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — espressif__esp32-c6 (supply_voltage_max_v): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — espressif__esp32-c6 (gpio_count): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — espressif__esp32-c6 (package): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — espressif__esp32-c6 (operating_temp_max_c): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — nxp__lpc1768 (max_clock_mhz): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — nxp__lpc1768 (flash_kb): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — nxp__lpc1768 (ram_kb): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — nxp__lpc1768 (gpio_count): quoted row has different values across columns; manual review needed to confirm model column
- WARNING — infineon__xmc4500 (flash_kb): quoted row has different values across columns; manual review needed to confirm model column

## Recorded step latency (seconds)

- download: average 4.263, total 127.894 (30 samples)
- extraction: average 72.446, total 2100.924 (29 samples)
- search: average 0.002, total 0.055 (30 samples)
- validation: average 0.132, total 3.817 (29 samples)
