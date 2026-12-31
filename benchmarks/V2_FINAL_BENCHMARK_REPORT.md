# EvoHDL V2 Batch B verification

## Batch B physical handoff

The Batch B flow exports mapped Verilog, functional SDC, DEF floorplan hints, and scan-chain metadata. OpenROAD routes the SKY130 HD layout. OpenSTA and the native STA use the nominal corner, with native SPEF feedback reported separately from post-route signoff. The bridge applies instance protection during placement optimization and design repair. Power hookup and clock-tree synthesis can connect the protected gates. The routed timing check audits the protected instance types.

| PicoRV32 metric | EvoHDL v2 Batch B | Fresh Yosys+ABC | Improvement |
|---|---:|---:|---:|
| Mapped standard-cell area (um^2) | 79955.4336 | 77041.3888 | -3.7824% |
| Routed standard-cell area (um^2) | 97752.5 | 90974.8 | -7.4501% |
| Routed OpenSTA total power estimate (mW) | 1.03022624 | 2.98081595 | +65.4381% |
| Routed estimated max frequency (MHz) | 144.012513 | 116.150826 | +23.9875% |
| Routed setup WNS (ns) | 0 | 0 | n/a |
| Scan-chain count | 8 | 0 | n/a |
| Final P&R attempt process-tree peak RSS (MB) | 1212.273 | 1178.927 | -2.8285% |
| Peak RSS across P&R attempts (MB) | 1992.356 | 1178.927 | -68.9974% |
| TritonRoute DRC markers | 0 | 0 | n/a |
| Post-route OpenROAD antenna markers | 54 | 15 | n/a |
| Early OpenROAD power-grid markers | 2 | 2 | n/a |
| KLayout DRC | PASS | PASS | n/a |
| KLayout LVS from GDS-extracted SPICE | PASS | PASS | n/a |
| Magic GDS extraction peak RSS (KiB) | 655092 | 610212 | n/a |
| KLayout LVS comparison peak RSS (KiB) | 572248 | 565856 | n/a |
| Standalone KLayout geometry-extraction deck | INCOMPLETE | INCOMPLETE | n/a |
| LibreLane Netgen LVS | PASS | PASS | n/a |
| Netgen LVS from GDS-extracted SPICE | PASS | PASS | n/a |
| Formal equivalence | PASS | PASS | n/a |
| RTL-to-GDS status | PASS | FAIL | n/a |

The two-thread EvoHDL run reached 26 TritonRoute markers and hit the memory guard at 1992.356 MB sampled process-tree RSS. A one-thread retry used the iteration 8 database checkpoint. The table reports the highest sampled RSS across the attempts.

The one-thread routing pass recorded 382 → 382 → 382 → 27 → 6 → 1 → 1 → 0 TritonRoute violations across its completed iterations.

The initial power-grid stage reported one marker each for VPWR and VGND. Final OpenROAD IR analysis reported both nets connected on each routed design. The baseline flow exited with the early markers still recorded as deferred errors.

OpenROAD reported post-route antenna violations on both layouts. The KLayout DRC verdict reports the results of the installed SKY130 DRC deck.

KLayout’s standalone SKY130 LVS deck stalled during connectivity extraction in both hierarchical and flat modes. The bridge uses Magic to extract transistor-level SPICE directly from the final GDS and runs KLayout in batch mode to compare it with the foundry schematic. Netgen independently matched both GDS-extracted circuits. The Netgen reports are under `benchmarks/evidence/v2-batch-b/picorv32/magic_gds_lvs.rpt` and `benchmarks/evidence/v2-batch-b/abc/magic_gds_lvs.rpt`.

The PicoRV32 formal check held scan enable low. The mapped scan netlist contains 1,597 scanned bits across 8 chains. PicoRV32 retiming reported `no eligible improvement within verified retiming windows`.

Native SPEF feedback reported `PASS` with 7531 matched nets and 43.2391018 ns setup slack.

The Batch B GDSII and nominal SPEF are retained under `build/v2-batch-b/picorv32/` or the recorded physical run directory.

## Regressions

| Check | Result | Peak RSS (KiB) |
|---|---|---:|
| Native make -j2 | PASS | 765940 |
| Focused Batch A and B tests | 14 passed in 18.60s | 155184 |
| C++ self-test | PASS | 555560 |
| Existing unit suite | 364 passed, 1 skipped in 1323.70s (0:22:03) | 764692 |
| Focused unit suite with EVOHDL_NATIVE=0 | 8 passed, 6 skipped in 9.02s | 141496 |
| 10B hierarchical scale check | PASS | 270988 |
| Bundled EPFL equivalence | PASS | 164136 |
| PicoRV32 scan insertion and SE=0 proof | PASS | 118584 |
| PicoRV32 physical bridge invocation | Exit 1 | 30356 |
| PicoRV32 one-thread physical recovery | Exit 1 | 30304 |
| Yosys+ABC physical bridge invocation | Exit 1 | 30300 |
| Yosys+ABC KLayout LVS and native SPEF feedback | Exit 1 | 118992 |
| EvoHDL standalone KLayout deck and native SPEF feedback | Exit 1 | 120476 |
| Direct GDS extraction and Netgen LVS on both designs | PASS | 30304 |
| KLayout circuit comparison on both designs | PASS | 45532 |
| Final EvoHDL bridge on saved layout | PASS | 119412 |
| Final Yosys+ABC bridge on saved layout | Exit 1 | 119012 |
| Focused tests after final bridge changes | 14 passed in 10.87s | 157728 |

The run processed 10,000,031,965 AND nodes with 264.64 MiB master RSS and 154.85 MiB maximum worker RSS. Hierarchical LEC returned `EQUIVALENT`.

The bundled EPFL designs are combinational. Each was compared against the RTL after running with the Batch B retiming option. Scan insertion is inapplicable to those designs.

| Benchmark | LEC |
|---|---|
| adder | PASS |
| cavlc | PASS |
| ctrl | PASS |
| dec | PASS |
| int2float | PASS |
| priority | PASS |
| router | PASS |

## Timing and retiming scope

The Leiserson-Saxe solver covers bounded flat regions with compatible scalar flip-flops. A plan is applied only when the register moves preserve zero initial state, the physical cell boundaries, and the measured setup period. DEF wire estimates use available I/O and fixed-instance anchors. Native SPEF timing uses a worst-sink Elmore estimate for RC trees and a lumped bound for other graphs, under ideal clocks.

Reproduce the formal bundle with `python benchmarks/run_v2_batch_b.py --batch-a build/v2-batch-a/picorv32/batch-a --out build/v2-batch-b/picorv32`. Invoke `evohdl run --flow rtl2gds --bundle build/v2-batch-b/picorv32 --pdk-root /path/to/pdk`. Run verification sequentially with `EVOHDL_MAX_THREADS=2` and `/usr/bin/time -v`.
