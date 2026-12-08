# Flat Real-World RTL Optimization Benchmarks

Flat designs, no tiling, no deduplication. Area and period are in-repo pre-layout estimates (Sky130 liberty); they are not OpenSTA or post-route results.
The baseline is a direct unoptimised mapping, NOT Yosys/ABC or a commercial tool, so the delta is not a competitive comparison.

| design | suite | ANDs in -> opt | base area um2 | opt area um2 | area delta | base / opt period ns | status |
|---|---|---|---|---|---|---|---|
| adder | EPFL | 1020 -> 892 | 3862.45 | 3348.21 | -13.31% | 37.767 / 30.44 | CEC PASS |
| cavlc | EPFL | 693 -> 652 | 1993.16 | 1858.03 | -6.78% | 2.476 / 1.865 | CEC PASS |
| ctrl | EPFL | 174 -> 97 | 449.18 | 329.07 | -26.74% | 1.133 / 0.864 | CEC PASS |
| dec | EPFL | 304 -> 304 | 1166.12 | 1166.12 | +0.00% | 1.119 / 1.119 | CEC PASS |
| int2float | EPFL | 260 -> 212 | 701.92 | 605.58 | -13.73% | 1.91 / 1.396 | CEC PASS |
| priority | EPFL | 978 -> 446 | 3261.88 | 1537.72 | -52.86% | 24.72 / 5.921 | CEC PASS |
| router | EPFL | 257 -> 190 | 897.11 | 599.32 | -33.19% | 5.287 / 2.919 | CEC PASS |
| picorv32_alu | RISC-V | 2125 -> 1832 | 6660.14 | 5560.33 | -16.51% | 9.933 / 11.94 | CEC PASS |
