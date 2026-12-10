# Flat Real-World RTL Optimization Benchmarks

On 2026-12-10, 8 of 23 EPFL circuits completed with CEC PASS. An additional 2 EPFL rows come from earlier verified runs.
The fresh rows used the reduced mapping search at effort 1. Ubuntu/WSL stopped accepting writes during the remaining runs.

All three MtM designs hit the 1,850,000 KiB allocation limit used while other runs were active. Their official BLIF inputs contain 16.2 to 23.3 million logic tables.
See [the raw benchmark results](real_results.json) for per-row provenance and errors.

Flat designs, no tiling, no deduplication. Area and period are in-repo pre-layout estimates (Sky130 liberty); they are not OpenSTA or post-route results.
The baseline is a direct unoptimised mapping, NOT Yosys/ABC or a commercial tool, so the delta is not a competitive comparison.

| design | suite | ANDs in -> opt | base area um2 | opt area um2 | area delta | base / opt period ns | status |
|---|---|---|---|---|---|---|---|
| adder | EPFL | 1020 -> 1017 | 3982.57 | 3369.48 | -15.39% | 26.768 / 36.691 | CEC PASS |
| arbiter | EPFL | - | - | - | - | - | INCOMPLETE |
| bar | EPFL | 3336 -> 3141 | 8630.78 | 8490.64 | -1.62% | 6.145 / 6.87 | CEC PASS |
| cavlc | EPFL | 693 -> 653 | 1984.4 | 1875.55 | -5.49% | 2.289 / 2.182 | CEC PASS |
| ctrl | EPFL | 174 -> 101 | 449.18 | 334.07 | -25.63% | 0.907 / 1.03 | CEC PASS |
| dec | EPFL | 304 -> 309 | 1166.12 | 1166.12 | +0.00% | 1.119 / 1.191 | CEC PASS |
| div | EPFL | - | - | - | - | - | INCOMPLETE |
| hyp | EPFL | - | - | - | - | - | INCOMPLETE |
| i2c | EPFL | 1342 -> 1146 | 4036.37 | 3583.44 | -11.22% | 1.796 / 2.115 | CEC PASS |
| int2float | EPFL | 260 -> 218 | 701.92 | 625.6 | -10.87% | 1.721 / 1.351 | CEC PASS |
| log2 | EPFL | - | - | - | - | - | INCOMPLETE |
| max | EPFL | - | - | - | - | - | INCOMPLETE |
| mem_ctrl | EPFL | - | - | - | - | - | INCOMPLETE |
| multiplier | EPFL | 27062 -> 25191 | 81272.95 | 79817.8 | -1.79% | 33.914 / 34.795 | CEC PASS |
| priority | EPFL | 978 -> 446 | 3261.88 | 1537.72 | -52.86% | 24.72 / 5.921 | CEC PASS |
| router | EPFL | 257 -> 190 | 897.11 | 599.32 | -33.19% | 5.287 / 2.919 | CEC PASS |
| sin | EPFL | - | - | - | - | - | INCOMPLETE |
| sixteen | EPFL | - | - | - | - | - | UNSUPPORTED |
| sqrt | EPFL | - | - | - | - | - | INCOMPLETE |
| square | EPFL | - | - | - | - | - | INCOMPLETE |
| twenty | EPFL | - | - | - | - | - | UNSUPPORTED |
| twentythree | EPFL | - | - | - | - | - | UNSUPPORTED |
| voter | EPFL | - | - | - | - | - | INCOMPLETE |
| picorv32_alu | RISC-V | 2125 -> 1832 | 6660.14 | 5560.33 | -16.51% | 9.933 / 11.94 | CEC PASS |
| picorv32 | RISC-V | - | - | - | - | - | INCOMPLETE |
| ibex | RISC-V | - | - | - | - | - | UNSUPPORTED |
