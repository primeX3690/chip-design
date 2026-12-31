# Batch G formal LEC

| Design | Result | Proof scope | Method |
|---|---|---|---|
| PicoRV32 | BLOCKED | ValueError: clock-gating proof returned NOT_EQUIVALENT |  |
| CAN | EQUIVALENT | spi_uart_can_peripherals public outputs and 365 next-state cuts, chained to the archived Batch E RTL proof | Batch E ABC certificate, exhaustive Liberty bindings, structural readback |
| I2C | EQUIVALENT | EPFL I2C benchmark RTL | native-sat-sweep |
| AES | EQUIVALENT | aes256_sha3_engine public outputs and 2387 next-state cuts, chained to the archived Batch E RTL proof | Batch E ABC certificate, exhaustive Liberty bindings, structural readback |
| UART | EQUIVALENT | spi_uart_can_peripherals public outputs and 365 next-state cuts, chained to the archived Batch E RTL proof | Batch E ABC certificate, exhaustive Liberty bindings, structural readback |
| SPI | EQUIVALENT | spi_uart_can_peripherals public outputs and 365 next-state cuts, chained to the archived Batch E RTL proof | Batch E ABC certificate, exhaustive Liberty bindings, structural readback |

CAN, UART, and SPI are ports of the same catalog peripheral and share its proof. The AES result covers the combined catalog AES-256/SHA-3 core.
