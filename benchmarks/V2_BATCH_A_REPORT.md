# EvoHDL V2 Batch A

The comparison uses `sky130_fd_sc_hd__tt_025C_1v80.lib`, ideal clocks, a 50 ns period, 0.01 pF output loads, and OpenSTA statistical power with input activity 0.1 and duty cycle 0.5. Dynamic power includes switching and internal power. Frequency is derived from worst slack at this operating point. GNU time supplies per-run peak process RSS, excluding the OpenSTA process launched by Docker.

The PicoRV32 arms start from fresh RTL synthesis using the shared tapeout frontend and a cut-point proof against the RTL. Batch A applies the new passes after EvoHDL mapping and checks emitted connectivity with a second SAT proof. The EPFL arms are synthesized from RTL in this run. Both EvoHDL priority-encoder arms use one native mapping pass. Positive percentages represent improvements. Worst-slack differences use ns and the absolute baseline slack for percentage normalization.

## Regression runs

| Check | Result | Peak RSS (KiB) |
|---|---|---:|
| Native build, make -j2 | PASS | 708488 |
| Final native build, make -j2 | PASS | 702540 |
| Native self-test | PASS | 555992 |
| Focused Batch A tests | 9 passed in 6.01s | 77596 |
| Focused Batch A tests with EVOHDL_NATIVE=0 | 6 passed, 3 skipped in 3.78s | 57872 |
| Existing native unit suite | 354 passed, 1 skipped in 1161.39s (0:19:21) | 707344 |
| Unit suite with EVOHDL_NATIVE=0 | 259 passed, 25 skipped in 392.94s (0:06:32) | 292560 |
| 10B scaling, checkout-backed store | Exit 1 | 124956 |
| 10B scaling, Linux-local store | PASS | 270808 |

The scaling run processed 10,000,031,965 AND nodes, with 264.46 MiB master RSS and 155.17 MiB maximum worker RSS. Hierarchical LEC returned `EQUIVALENT`.

## Side-by-side results

### picorv32

| Metric | EvoHDL v1 | EvoHDL v2 Batch A | Yosys+ABC | Batch A vs v1 | Batch A vs Yosys+ABC |
|---|---:|---:|---:|---:|---:|
| Area (um^2) | 81635.7952 | 69915.8048 | 77041.3888 | +14.3564% | +9.2490% |
| Dynamic power (uW) | 1784.482869 | 495.2382151 | 1797.910808 | +72.2475% | +72.4548% |
| Leakage power (uW) | 0.02531676913 | 0.02415895572 | 0.0247298626 | +4.5733% | +2.3086% |
| Total power (uW) | 1784.508117 | 495.2623858 | 1797.93546 | +72.2466% | +72.4538% |
| Worst slack (ns) | 35.52075577 | 35.52674866 | 37.5023613 | +0.005993 ns (+0.0169%) | -1.975613 ns (-5.2680%) |
| Estimated max frequency (MHz) | 69.06437822 | 69.09297547 | 80.01511516 | +0.0414% | -13.6501% |
| Peak RSS (KiB) | 188384 | 188212 | 182444 | +0.0913% | -3.1615% |
| Formal LEC | PASS | PASS | PASS | n/a | n/a |

Batch A inserted 40 clock gates for 1241 bits, merged 0 register bits, and applied 0 HVT swaps.

### adder

| Metric | EvoHDL v1 | EvoHDL v2 Batch A | Yosys+ABC | Batch A vs v1 | Batch A vs Yosys+ABC |
|---|---:|---:|---:|---:|---:|
| Area (um^2) | 3353.216 | 3353.216 | 4434.2528 | -0.0000% | +24.3792% |
| Dynamic power (uW) | 51.92180833 | 51.92180833 | 53.52964763 | -0.0000% | +3.0036% |
| Leakage power (uW) | 0.001208859457 | 0.001208859457 | 0.001795715576 | -0.0000% | +32.6809% |
| Total power (uW) | 51.92301614 | 51.92301614 | 53.53144661 | -0.0000% | +3.0046% |
| Worst slack (ns) | 21.11667824 | 21.11667824 | 28.83797646 | +0.000000 ns (+0.0000%) | -7.721298 ns (-26.7748%) |
| Estimated max frequency (MHz) | 34.62205657 | 34.62205657 | 47.25446023 | +0.0000% | -26.7327% |
| Peak RSS (KiB) | 159016 | 159260 | 116520 | -0.1534% | -36.6804% |
| Formal LEC | PASS | PASS | PASS | n/a | n/a |

Batch A inserted 0 clock gates for 0 bits, merged 0 register bits, and applied 0 HVT swaps.

### cavlc

| Metric | EvoHDL v1 | EvoHDL v2 Batch A | Yosys+ABC | Batch A vs v1 | Batch A vs Yosys+ABC |
|---|---:|---:|---:|---:|---:|
| Area (um^2) | 1875.5488 | 1875.5488 | 2058.224 | -0.0000% | +8.8754% |
| Dynamic power (uW) | 13.5475716 | 13.5475716 | 11.65061894 | -0.0000% | -16.2820% |
| Leakage power (uW) | 0.000574135739 | 0.000574135739 | 0.0006092829574 | -0.0000% | +5.7686% |
| Total power (uW) | 13.54814503 | 13.54814503 | 11.65122831 | -0.0000% | -16.2808% |
| Worst slack (ns) | 47.95595932 | 47.95595932 | 48.66505432 | +0.000000 ns (+0.0000%) | -0.709095 ns (-1.4571%) |
| Estimated max frequency (MHz) | 489.2270539 | 489.2270539 | 749.094151 | +0.0000% | -34.6908% |
| Peak RSS (KiB) | 160956 | 161176 | 116756 | -0.1367% | -38.0452% |
| Formal LEC | PASS | PASS | PASS | n/a | n/a |

Batch A inserted 0 clock gates for 0 bits, merged 0 register bits, and applied 0 HVT swaps.

### ctrl

| Metric | EvoHDL v1 | EvoHDL v2 Batch A | Yosys+ABC | Batch A vs v1 | Batch A vs Yosys+ABC |
|---|---:|---:|---:|---:|---:|
| Area (um^2) | 337.824 | 337.824 | 395.3792 | -0.0000% | +14.5570% |
| Dynamic power (uW) | 2.663171415 | 2.663171415 | 2.729451353 | -0.0000% | +2.4283% |
| Leakage power (uW) | 0.0001251006104 | 0.0001251006104 | 0.0001357274709 | -0.0000% | +7.8296% |
| Total power (uW) | 2.663296527 | 2.663296527 | 2.729587095 | -0.0000% | +2.4286% |
| Worst slack (ns) | 49.18650055 | 49.18650055 | 49.09549713 | +0.000000 ns (+0.0000%) | +0.091003 ns (+0.1854%) |
| Estimated max frequency (MHz) | 1229.25713 | 1229.25713 | 1105.579688 | +0.0000% | +11.1867% |
| Peak RSS (KiB) | 160608 | 160632 | 116644 | -0.0149% | -37.7113% |
| Formal LEC | PASS | PASS | PASS | n/a | n/a |

Batch A inserted 0 clock gates for 0 bits, merged 0 register bits, and applied 0 HVT swaps.

### dec

| Metric | EvoHDL v1 | EvoHDL v2 Batch A | Yosys+ABC | Batch A vs v1 | Batch A vs Yosys+ABC |
|---|---:|---:|---:|---:|---:|
| Area (um^2) | 1166.1184 | 1166.1184 | 1273.7216 | -0.0000% | +8.4479% |
| Dynamic power (uW) | 3.581759814 | 3.581759814 | 3.568795023 | -0.0000% | -0.3633% |
| Leakage power (uW) | 0.0002161042179 | 0.0002161042179 | 0.000225084687 | -0.0000% | +3.9898% |
| Total power (uW) | 3.581975761 | 3.581975761 | 3.569020009 | -0.0000% | -0.3630% |
| Worst slack (ns) | 49.05950165 | 49.05950165 | 49.01815414 | +0.000000 ns (+0.0000%) | +0.041348 ns (+0.0844%) |
| Estimated max frequency (MHz) | 1063.266084 | 1063.266084 | 1018.489811 | +0.0000% | +4.3963% |
| Peak RSS (KiB) | 158440 | 158368 | 116424 | +0.0454% | -36.0269% |
| Formal LEC | PASS | PASS | PASS | n/a | n/a |

Batch A inserted 0 clock gates for 0 bits, merged 0 register bits, and applied 0 HVT swaps.

### int2float

| Metric | EvoHDL v1 | EvoHDL v2 Batch A | Yosys+ABC | Batch A vs v1 | Batch A vs Yosys+ABC |
|---|---:|---:|---:|---:|---:|
| Area (um^2) | 619.344 | 619.344 | 665.6384 | -0.0000% | +6.9549% |
| Dynamic power (uW) | 4.09633094 | 4.09633094 | 3.632344829 | -0.0000% | -12.7737% |
| Leakage power (uW) | 0.0002265716503 | 0.0002265716503 | 0.0001971363905 | -0.0000% | -14.9314% |
| Total power (uW) | 4.096557404 | 4.096557404 | 3.632542075 | -0.0000% | -12.7738% |
| Worst slack (ns) | 48.81607437 | 48.81607437 | 48.89992142 | +0.000000 ns (+0.0000%) | -0.083847 ns (-0.1715%) |
| Estimated max frequency (MHz) | 844.6476497 | 844.6476497 | 909.0259691 | +0.0000% | -7.0821% |
| Peak RSS (KiB) | 160072 | 160224 | 116136 | -0.0950% | -37.9624% |
| Formal LEC | PASS | PASS | PASS | n/a | n/a |

Batch A inserted 0 clock gates for 0 bits, merged 0 register bits, and applied 0 HVT swaps.

### priority

| Metric | EvoHDL v1 | EvoHDL v2 Batch A | Yosys+ABC | Batch A vs v1 | Batch A vs Yosys+ABC |
|---|---:|---:|---:|---:|---:|
| Area (um^2) | 3264.3808 | 3264.3808 | 3682.2816 | -0.0000% | +11.3490% |
| Dynamic power (uW) | 30.33307894 | 30.33307894 | 29.56516437 | -0.0000% | -2.5974% |
| Leakage power (uW) | 0.001111660763 | 0.001111660763 | 0.0008621509617 | -0.0000% | -28.9404% |
| Total power (uW) | 30.33418943 | 30.33418943 | 29.56602657 | -0.0000% | -2.5981% |
| Worst slack (ns) | 30.8266201 | 30.8266201 | 31.01722336 | +0.000000 ns (+0.0000%) | -0.190603 ns (-0.6145%) |
| Estimated max frequency (MHz) | 52.15564524 | 52.15564524 | 52.67933237 | +0.0000% | -0.9941% |
| Peak RSS (KiB) | 117012 | 117024 | 116836 | -0.0103% | -0.1609% |
| Formal LEC | PASS | PASS | PASS | n/a | n/a |

Batch A inserted 0 clock gates for 0 bits, merged 0 register bits, and applied 0 HVT swaps.

### router

| Metric | EvoHDL v1 | EvoHDL v2 Batch A | Yosys+ABC | Batch A vs v1 | Batch A vs Yosys+ABC |
|---|---:|---:|---:|---:|---:|
| Area (um^2) | 594.32 | 594.32 | 648.1216 | -0.0000% | +8.3012% |
| Dynamic power (uW) | 2.431906068 | 2.431906068 | 2.602498284 | -0.0000% | +6.5549% |
| Leakage power (uW) | 0.0002089446532 | 0.0002089446532 | 0.0001776956221 | -0.0000% | -17.5857% |
| Total power (uW) | 2.432115025 | 2.432115025 | 2.602675977 | -0.0000% | +6.5533% |
| Worst slack (ns) | 47.22602844 | 47.22602844 | 47.83295822 | +0.000000 ns (+0.0000%) | -0.606930 ns (-1.2689%) |
| Estimated max frequency (MHz) | 360.4939629 | 360.4939629 | 461.4585698 | +0.0000% | -21.8795% |
| Peak RSS (KiB) | 161620 | 161792 | 116904 | -0.1064% | -38.3973% |
| Formal LEC | PASS | PASS | PASS | n/a | n/a |

Batch A inserted 0 clock gates for 0 bits, merged 0 register bits, and applied 0 HVT swaps.

## Scope

The supplied SKY130 HD corner provides integrated clock gates. MBFF selection requires positive-edge flops with matching clock, feedback enable, and asynchronous control nets. A single shared asynchronous clear or preset is eligible when the bank preserves polarity, characterized timing arcs, and total control-pin capacitance. MBFF and HVT require suitable characterized variants. Their guards use ideal-clock STA, with an additional conservative hold check for MBFF. The focused tests use a structural MBFF fixture and labeled threshold-voltage variants to exercise their guards. The low-transparent latch fallback is synthesizable and lacks physical characterization. Internal timing for the edited netlist assumes ideal clocks. OpenSTA measures the emitted gate netlists before placement.

Reproduce an arm with `python benchmarks/run_v2_batch_a.py DESIGN ARM --work build/v2-batch-a/DESIGN/ARM --sta sta`. Run each invocation under `/usr/bin/time -v` with `EVOHDL_MAX_THREADS=2` and `OMP_NUM_THREADS=2`. Raw run logs and metrics are under `build/v2-batch-a/`.

Enable Batch A with `python -m evohdl.eda synth design.v --top top --out gates.v --lib libs/sky130_fd_sc_hd__tt_025C_1v80.lib --v2-power-opt`. Individual switches are `--clock-gating`, `--mbff`, and `--multi-vt`. `--mbff-benchmark-macros` permits bank wrappers made from discrete flops.
