# EvoHDL competitive synthesis benchmark

19 of 23 public designs passed equivalence in both arms with the default ABC recipe. Verified fast-recipe fallbacks bring comparison coverage to 22 of 23. The project suite covers 20 EPFL designs and three full RISC-V cores. The Liberty corner is SKY130 HD TT, 25 °C, 1.80 V.

## Measured results against Yosys + ABC

| Metric | Mean reduction vs ABC | Verified pairs with measurements |
|---|---:|---:|
| Cell area | -19.89% | 19 |
| Estimated power | -23.61% | 19 |
| Critical path | -4.87% | 19 |
| Peak process-tree RSS | +13.59% | 19 |
| Wall-clock time | -216.25% | 19 |

Each design contributes equally. A negative reduction means EvoHDL used more of that metric.

Both arms use the same Yosys elaboration and register mapping. EvoHDL maps the logic using native area, delay, and power-aware search. The reference arm uses the default `abc -liberty` mapping flow. Independent cut-point equivalence checks compare the emitted gates at all primary outputs and state-cell inputs with the lowered RTL and preserve the same state-cell interface. Undefined RTL bits use the same Yosys zero resolution in both arms. The large structural EPFL recovery runs use a shared direct logic lowering profile. The CSV flags cases where the default ABC recipe ran on the exported BLIF.

OpenSTA uses a 50 ns period, zero input and output delay, 50 ps input transition, 10 fF output load, and 0.1 input activity. The timing and power estimates precede placement and routing. Power is vectorless. Runtime and peak RSS include the monitored end-to-end synthesis and proof worker. Peak RSS is a sampled aggregate in decimal MB. The worker stops at 2,600 MiB of aggregate RSS or below 384 MiB of guest memory available. This host uses OpenSTA through its existing local container wrapper. The sampled synthesis RSS covers the worker tree, and the wall time includes waiting for OpenSTA. Jobs overlapped with the physical run, so runtime measurements reflect this shared WSL session. Timing and power replays use the proved gate netlist by hash and retain the original synthesis worker runtime and memory measurements.

[Raw measurements](results.csv) · [Input hashes](source_manifest.json) · [Tuning records](tuning_results.json)

[EPFL benchmarks](https://github.com/lsils/benchmarks) · [SERV source](https://github.com/olofk/serv) · [FemtoRV source](https://github.com/BrunoLevy/learn-fpga/tree/master/FemtoRV)

## Autonomous PPA search

The fixed seed and bounded trial counts require no tuning flags. The search uses EvoHDL’s cross-entropy population search, tabular Q-learning, and Bayesian tuner. It scores the native candidates with power × delay² × area and emits the top candidate that passed native proof. For large logic cones, the tuning trials use a deterministic window of the design's AIG, then transfer the selected mapper and sizing weights to the full cone at the design clock. The complete emitted netlist must pass the independent cut-point proof. The reported OpenSTA metrics use the same estimator for both arms.

The search selected a tuned recipe on 20 of 23 designs with a recorded winner.

On the 23 comparable training circuits or windows, the selected recipe reduced the native cost by 36.94% on average against EvoHDL’s default recipe. The full-design comparison uses OpenSTA.

## Incomplete comparisons

- `div` / `abc_liberty` · MEMORY_LIMIT · equivalence UNKNOWN
- `hyp` / `abc_liberty` · MEMORY_LIMIT · equivalence UNKNOWN · recovered netlist measurements recorded in the CSV
- `log2` / `abc_liberty` · MEMORY_LIMIT · equivalence UNKNOWN
- `multiplier` / `abc_liberty` · TIMEOUT · equivalence UNKNOWN

## ABC fast-profile measurements

These additional rows use the documented Yosys fast Liberty recipe and have their own entries in the raw CSV. The headline statistics use the default ABC recipe. [Yosys ABC documentation](https://yosyshq.readthedocs.io/projects/yosys/en/v0.53/cmd/abc.html)

- `div` · PASS · equivalence PASS
- `hyp` · MEMORY_LIMIT · equivalence UNKNOWN
- `log2` · PASS · equivalence PASS
- `multiplier` · PASS · equivalence PASS

The default ABC and fast ABC `hyp` mapping replays reached the 420-second ABC AIG equivalence limit. The recovered netlist measurements carry an unknown proof verdict.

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
| 0% | -19.89% | -23.61% |
| 5% | -26.20% | -30.11% |
| 10% | -33.21% | -37.34% |
| 15% | -41.05% | -45.42% |

## Reproduce

Run from the repository root with Yosys, ABC and OpenSTA on `PATH`. The suite uses the staged native library built by the PicoRV32 bootstrap. Supply a separate scratch volume for large intermediate files. `--cached-sta` uses the locally installed LibreLane tool image on hosts without a standalone OpenSTA binary.

```sh
bash tapeout_picorv32/bootstrap.sh
python3 benchmarks/competitive_suite/run_suite.py --resume --scratch-dir /path/to/scratch
python3 benchmarks/competitive_suite/scale.py
python3 benchmarks/competitive_suite/report.py
```

