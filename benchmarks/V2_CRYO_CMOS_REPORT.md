# EvoHDL v2 Batch D Cryo-CMOS verification

Batch D adds opt-in 4.2 K and 77 K Liberty corners to flat synthesis and native STA. The measured benchmark is an 8-bit command datapath with two pulse outputs. All arms use the same RTL, 5 ns cycle, output loads and switching stimulus. The room-temperature reference uses the bundled 1.0 V generic Liberty. The 4.2 K and 77 K arms use its analytical corner estimates at 0.50 V and 0.55 V respectively.

## Temperature and power comparison

| Metric | EvoHDL at 300 K | EvoHDL at 4.2 K, power-first | EvoHDL at 4.2 K, area objective | EvoHDL at 77 K, power-first |
|---|---:|---:|---:|---:|
| Mapped area (µm²) | 105.000 | 118.500 | 106.000 | 114.000 |
| Estimated total power (mW) | 0.0197591624 | 0.0054874525 | 0.0049241741 | 0.0063838080 |
| Energy per cycle (fJ) | 98.795812 | 27.437262 | 24.620871 | 31.919040 |
| Energy-delay product (fJ/MHz) | 0.24648666 | 0.11907816 | 0.13291045 | 0.11068269 |
| Estimated maximum frequency (MHz) | 400.816063 | 230.413887 | 185.244056 | 288.383296 |
| Native setup WNS at 5 ns (ns) | +2.505090 | +0.659984 | −0.398284 | +1.532393 |
| Worst same-edge pulse skew (ps) | 107.500000 | **7.750105** | 7.750105 | **5.146929** |
| Pulse buffers inserted | 0 | 1 | 1 | 1 |
| GNU time peak RSS (KiB) | 60,232 | 46,204 | 61,096 | 46,372 |
| Formal LEC, internal and Yosys | PASS | PASS | PASS | PASS |

The 4.2 K power-first arm reduced modeled total power by **72.2283%** and energy-delay product by **51.6898%** versus 300 K. The comparison includes the voltage change. At the same 4.2 K and 0.50 V, the area objective consumed less power and missed the 5 ns setup target by 0.398 ns. The power-first arm met that target with 0.660 ns of slack. The conservative per-channel estimate assigns the full design power to one channel and is below 10 mW.

Energy per cycle uses total estimated power and the 200 MHz operating frequency. Energy-delay product uses that energy divided by the maximum frequency estimated from native STA. Power includes activity-dependent capacitive switching and cell leakage. The 4.2 K and 77 K results are pre-layout estimates with a simplified EKV-inspired voltage and temperature model. Pulse skew measures the deterministic same-edge arrival spread. Tape-out qualification requires a characterized PDK and extracted routes, including the actual clock network and noise.

## Yosys+ABC comparison

| Metric | EvoHDL v2 Cryo-CMOS, 4.2 K | Yosys+ABC, 300 K | EvoHDL improvement |
|---|---:|---:|---:|
| Mapped area (µm²) | 118.500000 | 110.000000 | −7.727273% |
| Estimated total power (mW) | 0.0054874525 | 0.0205975247 | +73.358680% |
| Estimated maximum frequency (MHz) | 230.413887 | 609.636136 | −62.204687% |
| GNU time peak RSS (KiB) | 46,204 | 39,200 | −17.867347% |
| Native setup WNS at 5 ns (ns) | +0.659984 | +3.359677 | |
| Worst same-edge pulse skew (ps) | 7.750105 | 107.500000 | |
| Independent Yosys LEC | PASS | PASS | |

Percentages use unrounded measurements and the Yosys+ABC result as the denominator. Lower area, power and RAM rank as improvements. Higher maximum frequency ranks as an improvement. ABC mapped against a syntax-normalized copy of the generic Liberty with the same cell functions, areas and timing values. Native STA and the same power estimator evaluated both mapped results. **LEC = PASS** for both netlists.

## Regression checks

| Check | Result | GNU time peak RSS (KiB) |
|---|---|---:|
| C++17 build with `make -C native -j2` | PASS | 769,880 |
| `bash native/selftest.sh` | PASS | 547,064 |
| Full unit suite | 380 passed, 2 skipped | 768,756 |
| Final Batch A–D focused suite | 32 passed | 172,256 |
| 10B-gate hierarchical regression | PASS, EQUIVALENT | 274,880 |

The focused suite covers one-register characterized ICG insertion and cycle-level formal equivalence, characterized and estimated corners, high-stack exclusion, capacity for buffer repair, extracted RC scaling, and mapped-netlist timing readback.

The 10B run processed 10,000,031,965 AND nodes in 30,695 tiles and 960 regions. Leaf, intra-region and inter-region LEC all passed. The master peaked at 268.4375 MiB, with two workers peaking at 158.3047 MiB and 145.9688 MiB. Summing those per-process peaks gives a conservative upper bound of 572.711 MiB. The first run disconnected writing to the Windows-mounted store. The passing run used a fresh WSL-local store.

## Usage

```sh
evohdl synth sequencer.v --top sequencer --out sequencer.gates.v \
  --lib corner.lib --cryo-temp 4K --cryo-power-first \
  --pulse-jitter-max 25 --pulse-ports 'pulse_*' 'readout_*' --lec
```

`--cryo-cmos` selects 4.2 K by default. `--cryo-temp 77K` selects 77 K. By default the flow finds output names with a `pulse`, `readout` or `qubit` component. `--pulse-ports` sets an explicit matched group. The CLI writes `.cryo.sdc` timing and cell-preservation constraints and a `.cryo.def` shield overlay. Apply the overlay to the design with a routed VSS reference. Native `sta --mapped` can validate an extracted SPEF using the same corner and pulse selectors. A selected pulse group with an untimed or out-of-budget path returns a nonzero status.

Characterized corners retain their Liberty timing tables. Liberty cell attributes `cryo_min_voltage` and `cryo_stack_depth` describe low-voltage eligibility. Optional library attributes `cryo_wire_cap_scale` and `cryo_wire_resistance_scale` describe scaling from room-temperature interconnect data. Analytic fallback uses representative mobility and threshold shifts for screening. Cryogenic clock gating uses a Liberty latch-based ICG with characterized clock-to-output timing. The thermal estimate and setup result assume an ideal clock.

To reproduce the benchmark arms, run the following commands sequentially from the repository root with Python, Yosys, GNU time and the compiled native kernel available.

```sh
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 PYTHONPATH=.
make -C native -j2
for arm in 300k 4k 4k-timing 77k yosys; do
  /usr/bin/time -v python benchmarks/run_v2_batch_d.py "$arm" --out "build/v2-batch-d/$arm"
done
/usr/bin/time -v bash native/selftest.sh
/usr/bin/time -v python -m pytest -q tests/unit
scale_dir=$(mktemp -d)
/usr/bin/time -v python scripts/scale_10b.py --gates 10000000000 --workers 2 \
  --store "$scale_dir/hier.evt" --json build/v2-batch-d/scale_10b.json
```

The analytical model follows the direction of the published mobility and threshold trends. The output uses `SHIELDNET` for shielding and edge-specific `set_min_delay` and `set_max_delay` for pulse timing. [Cryogenic Characterization of 28 nm Bulk CMOS Technology](https://arxiv.org/abs/1806.01142) · [Cryogenic MOSFET Threshold Voltage Model](https://arxiv.org/abs/1904.09911) · [LEF/DEF 5.8 reference](https://coriolis.lip6.fr/doc/lefdef/lefdefref/DEFSyntax.html) · [OpenSTA SDC commands](https://github.com/The-OpenROAD-Project/OpenSTA/blob/master/sdc/Sdc.tcl)
