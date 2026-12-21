# EvoHDL competitive synthesis benchmark

EvoHDL passed formal equivalence on 23 of 23 public designs. 22 passed in both arms with the default ABC recipe. Verified fast-recipe fallbacks bring comparison coverage to 23 of 23. The project suite covers 20 EPFL designs and three full RISC-V cores. The Liberty corner is SKY130 HD TT, 25 °C, 1.80 V.

Measurements used Yosys 0.52 (fee39a3), ABC 1.01, and OpenSTA 2.7.0.

## Measured results against Yosys + ABC

| Metric | Mean reduction vs ABC | Verified pairs with measurements |
|---|---:|---:|
| Cell area | -4.75% | 22 |
| Estimated power | -6.41% | 22 |
| Critical path | -5.67% | 22 |
| Peak process-tree RSS | +0.42% | 22 |
| Wall-clock time | -57.24% | 22 |

Across the 22 fully measured pairs, the reduction in total cell area was -20.16% and the reduction in total estimated power was -28.11%.

19 measured pairs met the 50 ns constraint in both arms. Their mean area and power reductions were +3.26% and +0.17%.

The suite-wide target is still open. It requires 100% formal equivalence, timing closure, and at least 5% reduction in both mean cell area and estimated power.

| Design | Arm | Setup WNS (ns) |
|---|---|---:|
| div | abc_liberty | -744.802 |
| div | evohdl | -335.425 |
| hyp | abc_liberty | -3446.936 |
| hyp | evohdl | -2387.369 |
| sqrt | abc_liberty | -756.746 |
| sqrt | evohdl | -515.567 |

### PicoRV32

| Arm | Cells | Area (µm²) | Estimated power (mW) | Setup WNS (ns) | Formal |
|---|---:|---:|---:|---:|---|
| EvoHDL | 6384 | 72240.5344 | 1.63961039 | 0.0 | PASS |
| Yosys + ABC | 5707 | 77041.3888 | 1.79793546 | 0.0 | PASS |

Each design contributes equally. A negative reduction means EvoHDL used more of that metric.

Both arms use the same Yosys elaboration and register mapping. EvoHDL maps the logic using native area, delay, and power-aware search. The reference arm uses the default `abc -liberty` mapping flow. Independent cut-point equivalence checks compare the emitted gates at all primary outputs and state-cell inputs with the lowered RTL and preserve the same state-cell interface. Undefined RTL bits use the same Yosys zero resolution in both arms. The large structural EPFL recovery runs use a shared direct logic lowering profile. The CSV flags cases where the default ABC recipe ran on the exported BLIF.

OpenSTA uses a 50 ns period, zero input and output delay, 50 ps input transition, 10 fF output load, and 0.1 input activity. The timing and power estimates precede placement and routing. Power is vectorless. Runtime and peak RSS include the monitored end-to-end synthesis and proof worker. Peak RSS is a sampled aggregate in decimal MB. The worker stops at 2,600 MiB of aggregate RSS or below 384 MiB of guest memory available. This host uses OpenSTA through its existing local container wrapper. The sampled synthesis RSS covers the worker tree, and the wall time includes waiting for OpenSTA. Runtime measurements reflect a shared WSL session. Timing and power replays use the proved gate netlist by hash and retain the original synthesis worker runtime and memory measurements.

[Raw measurements](results.csv) · [Input hashes](source_manifest.json)

[EPFL benchmarks](https://github.com/lsils/benchmarks) · [SERV source](https://github.com/olofk/serv) · [FemtoRV source](https://github.com/BrunoLevy/learn-fpga/tree/master/FemtoRV)

## Mapping changes

The earlier checked-in PicoRV32 comparison recorded 6,517 EvoHDL cells and 5,831 Yosys + ABC cells. In that run, the EvoHDL cone used 544 clock inverters and the ABC cone used 93. EvoHDL also skipped Boolean optimization on the full cone when tuning used a smaller window. The refreshed flow runs a bounded rewrite and resubstitution pass on the full cone where its size permits, then uses Liberty area, leakage, and switching capacitance to rank candidate cuts and equivalent pin bindings.

## Autonomous PPA search

The fixed seed and bounded trial counts require no tuning flags. The search uses EvoHDL’s cross-entropy population search, tabular Q-learning, and Bayesian tuner. The area and power objective ranks timing-feasible candidates by squared cell area and estimated switching power. For large logic cones, tuning uses a deterministic window before candidate evaluation on the full cone at the design clock. The optimization shares mux select decoding where the same selector sequence drives a bank of complete mux trees. On small, deep cones, OpenSTA compares covers of the original and optimized AIG before the final choice. The complete emitted netlist must pass the independent cut-point proof. The reported OpenSTA metrics use the same estimator for both arms.

The search selected a tuned recipe on 13 of 15 designs with a recorded winner.

## Incomplete comparisons

- `log2` / `abc_liberty` · TIMEOUT · equivalence UNKNOWN

## ABC fast-profile measurements

These additional rows use the documented Yosys fast Liberty recipe and have their own entries in the raw CSV. The headline statistics use the default ABC recipe. [Yosys ABC documentation](https://yosyshq.readthedocs.io/projects/yosys/en/v0.53/cmd/abc.html)

| Design | Fast arm status | Formal | EvoHDL area reduction | EvoHDL power reduction |
|---|---|---|---:|---:|
| div | PASS | PASS | +25.88% | +24.40% |
| log2 | PASS | PASS | -9.24% | -18.50% |
| multiplier | PASS | PASS | +20.50% | -121.77% |

## Controlled capacity sweep

The same MAC16 AIG tile is replicated with independent inputs in both arms. EvoHDL synthesizes the shared module once and streams the hierarchy. The flat arm expands the same logic before mapping. This measures repeated-structure scaling. Each nominal gate point rounds down to the nearest complete tile. `BLOCK_PASS` covers the unique module, with sampled simulation across the emitted hierarchy.

| AIG AND nodes | Streaming peak MB / wall s | Flat peak MB / wall s | Flat / streaming memory | Flat / streaming wall time |
|---:|---:|---:|---:|---:|
| 8,364 | 122.561 / 18.222 (PASS) | 126.681 / 37.765 (PASS) | 1.03× | 2.07× |
| 98,277 | 122.556 / 14.584 (PASS) | 879.682 / 198.264 (PASS) | 7.18× | 13.59× |
| 999,498 | 126.976 / 13.892 (PASS) | 2136.285 / 90.677 (MEMORY_LIMIT) | Unavailable | Unavailable |
| 9,999,162 | 192.893 / 21.331 (PASS) | 706.564 / 46.598 (MEMORY_LIMIT) | Unavailable | Unavailable |

The completed streaming endpoints grew 1,195.5× in AIG size and 1.57× in peak RSS. The observed endpoint exponent was 0.064.

The largest completed ratios were 7.18× for memory and 13.59× for wall time. A stopped flat run provides a censored measurement. The 100× memory and compute claims remain unverified.

## Commercial baseline model

Synopsys and Cadence runs require licensed tools and matched constraints. The following what-if model applies the same hypothetical improvements to either vendor’s ABC-based proxy. A positive figure is the mean remaining EvoHDL reduction. Values are scenario outputs from the measured pairs and carry no vendor performance estimate.

| Hypothetical vendor improvement over ABC | Modeled EvoHDL area reduction | Modeled EvoHDL power reduction |
|---:|---:|---:|
| 0% | -4.75% | -6.41% |
| 5% | -10.27% | -12.01% |
| 10% | -16.39% | -18.23% |
| 15% | -23.24% | -25.18% |

## Reproduce

Run from the repository root with Yosys, ABC and OpenSTA on `PATH`. The suite uses the staged native library built by the PicoRV32 bootstrap. Supply a separate scratch volume for large intermediate files. `--cached-sta` uses the locally installed LibreLane tool image on hosts without a standalone OpenSTA binary.

```sh
bash tapeout_picorv32/bootstrap.sh
python3 benchmarks/competitive_suite/run_suite.py \
  --work-dir benchmarks/competitive_suite/.work/recheck --scratch-dir /path/to/scratch
```

The recheck directory contains the resulting CSV and proof logs.

To reprove the published PicoRV32 netlist against RTL, run

```sh
python3 tapeout_picorv32/synthesize.py --arm evohdl --work tapeout_picorv32/.work/rtl-check \
  --check-netlist tapeout_picorv32/netlist/picorv32_evohdl.v
```

