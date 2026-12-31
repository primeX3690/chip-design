# EvoHDL v2 Batch E silicon-to-systems verification

## Digital IP catalog

`evohdl ip generate` emits parameterized SystemVerilog, a testbench, a synthesized gate netlist and a SHA-256-bound equivalence certificate. The testbench must pass before the tool issues a certificate. Yosys elaborated and synthesized each core. ABC SAT-sweeping proved equivalence for every public output and matched register next-state function. The generator also supports Yosys temporal induction when synthesis changes the state boundary.

| Core | Implemented interface | Functional verification | Formal LEC | Peak RSS (KiB) |
|---|---|---|---|---:|
| `axi4_lite_interconnect` | Independent AXI4-Lite read and write arbitration, address decoding, byte strobes and backpressure | Data before address, separately acknowledged write channels, response addressing, readback and decode error | PASS, 88 matched state bits | 121,564 |
| `spi_uart_can_peripherals` | SPI master modes 0–3, UART 8N1, Classical CAN base data frames with up to eight payload bytes | SPI and UART loopback, two-node CAN data and ACK, including stuffed bits | PASS, 365 matched state bits | 71,932 |
| `aes256_sha3_engine` | AES-256 block encryption and streaming SHA3-256 | AES known answer, SHA3-256 short input, a rate-sized input, padding and a multiblock message | PASS, 2,387 matched state bits | 378,564 |
| `space_watchdog_tmr` | Saturating configurable watchdog with lane disagreement and a majority vote | Expiry, saturation, kick and a single simulated lane upset | PASS, 24 matched state bits | 27,616 |

**LEC = PASS** for all four generated default configurations. [AXI certificate](evidence/v2-batch-e/axi4_lite_interconnect-final/lec_certificate.json) · [Peripheral certificate](evidence/v2-batch-e/spi_uart_can_peripherals-final/lec_certificate.json) · [AES/SHA3 certificate](evidence/v2-batch-e/aes256_sha3_engine-final/lec_certificate.json) · [Watchdog certificate](evidence/v2-batch-e/space_watchdog_tmr-final/lec_certificate.json)

The CAN controller targets nominal base-frame timing and a wired-AND transceiver. Full ISO 11898 interoperability and fault confinement require a separate conformance campaign. The catalog emits a standalone SHA3 χ slice for `--sca-shield` and a scalar watchdog source for `--rad-hard-tmr`. Both protection entry points passed native equivalence. Cryptographic known-answer checks establish correct digital results for the tested inputs. [Arm AXI4-Lite](https://documentation-service.arm.com/static/5f915bbcf86e16515cdc3b23#page=120) · [Bosch CAN 2.0 specification](https://www.tekeye.uk/downloads/can2spec.pdf) · [NIST AES](https://csrc.nist.gov/pubs/fips/197/final) · [NIST SHA-3](https://csrc.nist.gov/pubs/fips/202/final)

## Electro-thermal and timing model

The native C++ solver assembles a sparse resistive grid over placed DEF tiles. It computes static drop from mean current and transient peak drop from backward-Euler RC steps over the sampled switching workload. A finite-difference thermal mesh couples adjacent tiles and optional stacked tiers. Package coefficients and instance tier assignments can be supplied as JSON. Per-instance voltage and temperature factors derate native timing arcs before the final setup STA pass. The default package coefficients and activity stimulus are modeling assumptions. Foundry signoff requires calibrated package, power-grid and workload inputs.

### Routed PicoRV32 comparison

The new stage was applied to the preserved EvoHDL v2 Batch B route and its Yosys+ABC baseline with their matching DEF, gate netlist and nominal SPEF. Both runs use SKY130 HD at 1.8 V, a 50 ns cycle, a 12 × 12 mesh and 24 sampled activity steps. Simulation holds the EvoHDL scan inputs inactive and accounts for its buffered integrated clock gates. The ABC comparison uses the saved post-fill and extraction checkpoint from the Batch B run. The prior tape-out report records the physical backend exit and checks separately. [PicoRV32 tape-out report](../tapeout_picorv32/TAPEOUT_REPORT.md)

| Metric | EvoHDL v2 through Batch E | Yosys+ABC with the same Batch E analysis | EvoHDL improvement |
|---|---:|---:|---:|
| Modeled routed cell area (µm²) | 93,021.715200 | 86,497.958400 | −7.542093% |
| Estimated total power (mW) | 0.288985598 | 0.860447722 | +66.414508% |
| Physics-aware maximum frequency (MHz) | 147.733320 | 115.115523 | +28.334838% |
| Batch E signoff peak RSS (KiB) | 138,544 | 135,036 | −2.597826% |
| Saved final P&R attempt process-tree peak RSS (MiB) | 1,212.273 | 1,178.927 | −2.828504% |
| Maximum static IR drop (mV) | 0.001600245 | 0.004909232 | |
| Maximum transient IR drop (mV) | 0.002475216 | 0.005534020 | |
| Peak junction temperature (°C) | 25.082785519 | 25.243039024 | |
| Nominal setup WNS at 50 ns (ns) | +43.239101802 | +41.323327037 | |
| Thermal and IR-aware setup WNS at 50 ns (ns) | +43.231046322 | +41.313074251 | |

Percentages use unrounded values and the ABC arm as the denominator. Lower area, power and peak RSS rank as improvements. Higher frequency ranks as an improvement. The power estimates use simulated capacitive switching and Liberty leakage. The table measures the new signoff passes and cites previously recorded physical execution peaks. [EvoHDL tile maps](evidence/v2-batch-e/pico-placed-final/picorv32.physics.json) · [ABC tile maps](evidence/v2-batch-e/abc-placed-final/picorv32.physics.json)

## Hardware-in-the-loop

`--export-hil-model` builds a C ABI with scalar pins, explicit cycle advancement, switching power and a lumped junction-temperature estimate. Export also creates FMI 2.0 and 3.0 Co-Simulation archives for the build host. A C harness checked pin enumeration, cycle and state updates, invalid writes, reset, power and temperature. Separate checks opened each FMU archive, loaded its packaged library, initialized it and advanced a cycle through its FMI entry points. Models use a single synchronous cycle clock. FMI communication steps must be whole multiples of that cycle. [FMI 2.0 specification](https://github.com/modelica/fmi-standard/releases/tag/v2.0.4) · [FMI 3.0 specification](https://fmi-standard.org/docs/3.0.2/)

## Regression checks

| Check | Result | GNU time peak RSS (KiB) |
|---|---|---:|
| C++17 build with `make -C native -j2` | PASS | 774,324 |
| `bash native/selftest.sh`, including analytical electro-thermal checks | PASS | 539,904 |
| Batch A–E focused checks, including C ABI and both FMI versions | 37 passed | 171,052 |
| Full configured unit suite | 386 passed, 2 skipped | 767,528 |
| PicoRV32 `sta --mapped --multiphysics-signoff` | PASS | 139,516 |
| Fresh 10B-gate hierarchical run | PASS, EQUIVALENT | 276,524 |

The 10B run processed 10,000,031,965 AND nodes across 30,695 tiles and 960 regions. Leaf, intra-region and inter-region LEC all passed. The master and two workers peaked at 270.043, 157.969 and 145.508 MiB. The sum of those per-process peaks is 573.520 MiB. The C++ build, proofs and regressions ran sequentially with a two-thread limit and GNU time peak RSS measurements. [10B machine-readable results](evidence/v2-batch-e/scale_10b.json)

## Reproduction

```sh
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 PYTHONPATH=.
/usr/bin/time -v make -C native -j2
for core in axi4_lite_interconnect spi_uart_can_peripherals aes256_sha3_engine space_watchdog_tmr; do
  /usr/bin/time -v evohdl ip generate "$core" --out "build/v2-batch-e/$core"
done
/usr/bin/time -v python benchmarks/run_v2_batch_e.py evohdl --out build/v2-batch-e/pico-evohdl \
  --netlist "$EVO_ROUTED_V" --def "$EVO_PLACED_DEF" --spef "$EVO_NOMINAL_SPEF"
/usr/bin/time -v python benchmarks/run_v2_batch_e.py abc --out build/v2-batch-e/pico-abc \
  --netlist "$ABC_ROUTED_V" --def "$ABC_PLACED_DEF" --spef "$ABC_NOMINAL_SPEF"
/usr/bin/time -v bash native/selftest.sh
/usr/bin/time -v python -m pytest -q tests/unit
scale_dir=$(mktemp -d)
/usr/bin/time -v python scripts/scale_10b.py --gates 10000000000 --workers 2 \
  --store "$scale_dir/hier.evt" --json build/v2-batch-e/scale_10b.json
```

The `sources` field in each metrics file identifies the exact routed inputs. The HIL exporter accepts `evohdl synth model.v --top model --out model.gates.v --export-hil-model build/hil` for a supported synchronous design. [EvoHDL metrics](evidence/v2-batch-e/pico-placed-final/metrics.json) · [ABC metrics](evidence/v2-batch-e/abc-placed-final/metrics.json)
