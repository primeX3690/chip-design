# C++ kernel results (SKY130 HD, same library as the recorded Yosys+ABC numbers)

Machine: 1 vCPU / 4 GB sandbox. Every row was verified by the in-repo CEC; Yosys numbers are the *recorded* ones in
`benchmarks/reports/h2h_sky130_v7.jsonl` (best of `yosys_default`, `yosys_area_strong`), not re-run here.

## Head-to-head vs recorded Yosys+ABC (area mode, µm²)

| design | raw ANDs | C++ flow | Yosys best | vs Yosys | verified | C++ s | previous Python-flow s |
|---|---:|---:|---:|---:|---|---:|---:|
| add16 | 123 | 406.6 | 427.9104 | -4.97% | EQUIVALENT | 3.84 | 2.6 |
| add32 | 251 | 827.0 | 868.3328 | -4.76% | EQUIVALENT | 3.27 | 2.2 |
| mul8 | 472 | 1665.3 | 1836.7616 | -9.33% | EQUIVALENT | 3.99 | 5.8 |
| cmp16 | 110 | 332.8 | 351.5872 | -5.34% | EQUIVALENT | 4.72 | 3.9 |
| parity32 | 93 | 271.5 | 271.5104 | -0.00% | EQUIVALENT | 2.67 | 1.6 |
| mux32 | 93 | 236.5 | 236.4768 | +0.00% | EQUIVALENT | 2.45 | 1.2 |
| popcnt16 | 89 | 359.1 | 357.8432 | +0.35% | EQUIVALENT | 4.11 | 2.7 |
| shift16 | 162 | 503.0 | 570.5472 | -11.84% | EQUIVALENT | 3.98 | 3.2 |
| prio16 | 88 | 127.6 | 138.8832 | -8.11% | EQUIVALENT | 3.14 | 1.4 |
| sad4 | 450 | 1476.4 | 1597.7824 | -7.60% | EQUIVALENT | 4.9 | 9.0 |
| alu_basic | 257 | 713.2 | 771.9904 | -7.62% | EQUIVALENT | 4.84 | 5.6 |
| comparator_4bit | 32 | 73.8 | 86.3328 | -14.49% | EQUIVALENT | 4.13 | 1.8 |
| counter_4bit | 25 | 140.1 | 147.6416 | -5.09% | EQUIVALENT | 3.32 | 0.7 |
| fsm_seqdet | 26 | 118.9 | 130.1248 | -8.65% | EQUIVALENT | 3.27 | 1.2 |
| mult_seq8 | 436 | 2098.3 | 2157.0688 | -2.73% | EQUIVALENT | 3.09 | 5.4 |
| prime_alu32 | 2123 | 5925.7 | 5886.896 | +0.66% | EQUIVALENT | 25.78 | 68.5 |
| prime_alu32_shared | 1863 | 4968.5 | 5146.1856 | -3.45% | EQUIVALENT | 15.96 | 37.6 |
| epfl_adder | 1020 | 3348.2 | 3542.1472 | -5.48% | EQUIVALENT | 4.78 | 5.2 |
| epfl_ctrl | 174 | 325.3 | 367.8528 | -11.56% | EQUIVALENT | 5.19 | 3.7 |
| epfl_cavlc | 693 | 1870.5 | 2024.4416 | -7.60% | EQUIVALENT | 7.81 | 11.7 |
| epfl_int2float | 260 | 603.1 | 635.6096 | -5.12% | EQUIVALENT | 4.56 | 3.9 |
| epfl_router | 257 | 590.6 | 626.8512 | -5.79% | EQUIVALENT | 27.53 | 18.3 |
| epfl_dec | 304 | 1166.1 | 1171.1232 | -0.43% | EQUIVALENT | 6.92 | 4.3 |
| epfl_priority | 978 | 1654.1 | 2344.7488 | -29.46% | EQUIVALENT | 454.83 | 83.0 |

Designs smaller than Yosys: 20/24; mean difference -6.60%, median -5.34%.

## 50k+ gate scale runs (and the 7k-36k designs measured earlier with the Python flow)

Yosys / previous-flow columns are the recorded values from `benchmarks/reports/scale_sky130.jsonl` where that design was run
before. Peak RSS is the process high-water mark, so it accumulates over the rows in run order.

| design | raw ANDs | optimized ANDs | cells | area µm² | Yosys recorded | vs Yosys | previous Python flow (µm², s) | verified (method) | flow s | optimize s | map s | remap s | verify s | peak RSS MB |
|---|---:|---:|---:|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---:|
| mul32 | 8800 | 7895 | 4229 | 30787 | 33976 | -9.4% | 33055, 51 s | EQUIVALENT (native-sat-sweep) | 7.123 | 0.7 | 0.3 | 3.2 | 0.2 | 132 |
| mul64 | 36032 | 32183 | 16676 | 125639 | 134542 | -6.6% | 135273, 192 s | EQUIVALENT (native-sat-sweep) | 12.32 | 2.6 | 0.9 | 4.4 | 1.0 | 257 |
| lg_popcnt1024 | 7121 | 7121 | 4219 | 28771 | - | - | - | EQUIVALENT (native-sat-sweep) | 4.96 | 0.3 | 0.2 | 1.8 | 0.1 | 257 |
| lg_add4096 | 32763 | 36855 | 12290 | 112734 | - | - | - | EQUIVALENT (native-sat-sweep) | 7.834 | 1.7 | 0.4 | 2.7 | 0.5 | 257 |
| lg_shift1024 | 28674 | 28495 | 18953 | 89684 | - | - | - | EQUIVALENT (native-sat-sweep) | 13.669 | 1.5 | 0.4 | 8.2 | 0.5 | 257 |
| lg_mulsum64 | 73083 | 65020 | 41049 | 265719 | - | - | - | EQUIVALENT (native-sat-sweep) | 15.589 | 5.7 | 2.1 | 4.4 | 1.3 | 440 |
| lg_mul96 | 81696 | 72855 | 37316 | 284552 | - | - | - | EQUIVALENT (native-sat-sweep) | 24.923 | 7.2 | 2.1 | 10.9 | 2.3 | 514 |
| lg_mac96 | 83225 | 74011 | 37806 | 290875 | - | - | - | EQUIVALENT (native-sat-sweep) | 17.799 | 6.5 | 1.9 | 5.2 | 2.0 | 514 |
| mul128 | 145792 | 129911 | 66148 | 507526 | - | - | 547269, 888 s | EQUIVALENT (native-sat-sweep) | 43.414 | 12.1 | 3.8 | 19.0 | 4.3 | 853 |
