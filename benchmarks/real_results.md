# Flat Real-World RTL Optimization Benchmarks

All 20 EPFL arithmetic and random/control circuits completed with CEC PASS on 2026-12-10. 10 used the reduced multi-pass flow at effort 1 with native SAT checks. 10 used one rewrite and balance pass with ABC checks.

The `hyp` case used only Sky130 AND and inverter cells. The three EPFL MtM circuits hit the memory limit in the earlier run. Source hashes, search settings and proof engines are recorded with each completed row. [Raw benchmark results](real_results.json)

Flat designs, no tiling, no deduplication. Area and period are in-repo pre-layout estimates (Sky130 liberty); they are not OpenSTA or post-route results.
The baseline is a direct unoptimised mapping, NOT Yosys/ABC or a commercial tool, so the delta is not a competitive comparison.

| design | suite | ANDs in -> opt | base area um2 | opt area um2 | area delta | base / opt period ns | status |
|---|---|---|---|---|---|---|---|
| adder | EPFL | 1020 -> 1017 | 3982.57 | 3369.48 | -15.39% | 26.768 / 36.691 | CEC PASS |
| arbiter | EPFL | 11839 -> 11839 | 32319.75 | 32319.75 | +0.00% | 7.749 / 7.749 | CEC PASS |
| bar | EPFL | 3336 -> 3141 | 8630.78 | 8490.64 | -1.62% | 6.145 / 6.87 | CEC PASS |
| cavlc | EPFL | 693 -> 653 | 1984.4 | 1875.55 | -5.49% | 2.289 / 2.182 | CEC PASS |
| ctrl | EPFL | 174 -> 101 | 449.18 | 334.07 | -25.63% | 0.907 / 1.03 | CEC PASS |
| dec | EPFL | 304 -> 309 | 1166.12 | 1166.12 | +0.00% | 1.119 / 1.191 | CEC PASS |
| div | EPFL | 57247 -> 41562 | 196611.07 | 162729.82 | -17.23% | 621.407 / 568.559 | CEC PASS |
| hyp | EPFL | 214335 -> 213952 | 2114800.76 | 2111082.2 | -0.18% | 4882.198 / 4882.198 | CEC PASS |
| i2c | EPFL | 1342 -> 1146 | 4036.37 | 3583.44 | -11.22% | 1.796 / 2.115 | CEC PASS |
| int2float | EPFL | 260 -> 218 | 701.92 | 625.6 | -10.87% | 1.721 / 1.351 | CEC PASS |
| log2 | EPFL | 32060 -> 29705 | 94713.34 | 94012.67 | -0.74% | 60.329 / 54.258 | CEC PASS |
| max | EPFL | 2865 -> 2862 | 8829.72 | 8827.22 | -0.03% | 55.313 / 50.071 | CEC PASS |
| mem_ctrl | EPFL | 46836 -> 46766 | 138330.17 | 138265.11 | -0.05% | 27.138 / 24.297 | CEC PASS |
| multiplier | EPFL | 27062 -> 25191 | 81272.95 | 79817.8 | -1.79% | 33.914 / 34.795 | CEC PASS |
| priority | EPFL | 978 -> 855 | 3286.9 | 2930.31 | -10.85% | 25.756 / 26.947 | CEC PASS |
| router | EPFL | 257 -> 178 | 877.09 | 528.01 | -39.80% | 5.377 / 2.639 | CEC PASS |
| sin | EPFL | 5416 -> 5192 | 17733.26 | 17375.41 | -2.02% | 26.738 / 25.489 | CEC PASS |
| sixteen | EPFL | - | - | - | - | - | UNSUPPORTED |
| sqrt | EPFL | 24616 -> 20033 | 78629.16 | 66606.38 | -15.29% | 831.278 / 605.337 | CEC PASS |
| square | EPFL | 18484 -> 17607 | 66184.73 | 65551.62 | -0.96% | 28.171 / 29.017 | CEC PASS |
| twenty | EPFL | - | - | - | - | - | UNSUPPORTED |
| twentythree | EPFL | - | - | - | - | - | UNSUPPORTED |
| voter | EPFL | 13758 -> 11750 | 49839.05 | 42331.85 | -15.06% | 8.308 / 8.633 | CEC PASS |
| picorv32_alu | RISC-V | 2125 -> 1832 | 6660.14 | 5560.33 | -16.51% | 9.933 / 11.94 | CEC PASS |
| picorv32 | RISC-V | - | - | - | - | - | INCOMPLETE |
| ibex | RISC-V | - | - | - | - | - | UNSUPPORTED |
