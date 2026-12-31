# Batch G formal LEC

| Design | Result | Proof scope | Method |
|---|---|---|---|
| PicoRV32 (sky130) | EQUIVALENT | Yosys RTL synthesis with common sky130_fd_sc_hd__tt_025C_1v80 Liberty and certified cut points | RTL cut-point certificate and structural readback, matched-state SAT |
| PicoRV32 (nangate45) | EQUIVALENT | Yosys RTL synthesis with common NangateOpenCellLibrary Liberty and certified cut points. EvoHDL mapping considered an optimized shared mux decoder candidate | RTL cut-point certificate and structural readback, matched-state SAT |
| PicoRV32 (asap7) | EQUIVALENT | Yosys RTL synthesis with common asap7sc7p5t_AO_RVT_TT_nldm_211120 Liberty and certified cut points. EvoHDL mapping considered an optimized shared mux decoder candidate with a lower input capacitance cost | RTL cut-point certificate and structural readback, matched-state SAT |
| CAN | EQUIVALENT | spi_uart_can_peripherals public outputs and 365 next-state cuts, chained to the catalog RTL proof | ABC certificate, exhaustive Liberty bindings, structural readback, Batch G SAT |
| I2C | EQUIVALENT | EPFL I2C benchmark RTL | native-sat-sweep |
| AES | EQUIVALENT | aes256_sha3_engine public outputs and 2387 next-state cuts, chained to the catalog RTL proof | ABC certificate, exhaustive Liberty bindings, structural readback |
| UART | EQUIVALENT | spi_uart_can_peripherals public outputs and 365 next-state cuts, chained to the catalog RTL proof | ABC certificate, exhaustive Liberty bindings, structural readback, Batch G SAT |
| SPI | EQUIVALENT | spi_uart_can_peripherals public outputs and 365 next-state cuts, chained to the catalog RTL proof | ABC certificate, exhaustive Liberty bindings, structural readback, Batch G SAT |

CAN, UART, and SPI are ports of the same catalog peripheral and share its proof. The AES result covers the combined catalog AES-256/SHA-3 core.

The catalog AES/SHA-3 cut had setup WNS of -59.718 ns at the 50 ns timing check. The recovery pass skipped edits to that cut and its formal equivalence proof passed.
