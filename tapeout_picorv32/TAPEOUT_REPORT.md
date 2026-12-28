# PicoRV32 SKY130 tape-out flow

PicoRV32 uses the official full `picorv32` module at `ef203c2b0a3fb793280f5114941416c425c5b461` with its upstream parameter defaults. The flow targets SKY130 HD TT, 25 °C, 1.80 V, with a 50 ns clock and 35% floorplan utilization. OpenLane 2 uses `DRT_THREADS = 2` for detailed routing. [Upstream PicoRV32 RTL](https://github.com/YosysHQ/picorv32/blob/ef203c2b0a3fb793280f5114941416c425c5b461/picorv32.v)

| Metric | EvoHDL | Yosys + ABC |
|---|---:|---:|
| Mapped cell count | 6,464 | 5,831 |
| Mapped standard-cell area (µm²) | 81,531.9456 | 77,641.9648 |
| Pre-layout worst setup slack (ns) | 37.696499 | 36.090683 |
| Pre-layout WNS (ns) | 0 | 0 |
| Pre-layout estimated power (mW) | 1.68424 | 1.802914 |
| Formal cut-point equivalence | EQUIVALENT | EQUIVALENT |
| EvoHDL native cut-point CEC | EQUIVALENT | EQUIVALENT |
| Floorplanned die area (µm²) | 252,377.0304 | 240,885.3593 |
| Routed die area (µm²) | 252,377.0304 | 240,885.3593 |
| Routed instance count (including filler and taps) | 50,869 | 48,082 |
| Routed setup WNS (ns) | 0 | 0 |
| Routed hold WNS (ns) | 0 | 0 |
| Routed estimated power (mW) | 2.96562 | 3.138085 |
| TritonRoute rule checks | PASS (0) | PASS (0) |
| Magic DRC | PASS (0) | PASS (0) |
| KLayout DRC | PASS (0) | PASS (0) |
| Netgen LVS | PASS (0) | PASS (0) |
| Magic/KLayout stream-out XOR | PASS (0) | PASS (0) |
| Early OpenROAD power-grid markers | 2 | 2 |
| OpenROAD antenna-flagged nets | 13 | 16 |
| Physical flow status | PASS | PASS |
| Final invocation process-tree peak RSS (MB) | 1,208.013 | 1,154.58 |
| GDSII output | [Final snapshot](runs/evohdl_signoff_final/final/gds/picorv32.gds) | [Final snapshot](runs/abc_signoff_final/final/gds/picorv32.gds) |

## Build and integration audit

- The unmodified `native/build.sh` compiled in a staging copy under this directory. The synthesis commands load that library through `EVOHDL_NATIVE_LIB`.
- `integrations/openlane/evohdl_step.py` passes the flow’s Liberty to `python -m evohdl.eda synth --lib`. `evohdl/eda/cli.py` defaults to `tiny_generic.lib` unless a library is supplied. PicoRV32’s Verilog preprocessor directives trigger a frontend error in the direct CLI. `evohdl/self_improve_loop/openlane_runner.py` launches a containerized LibreLane flow using the installed PDK. The repository’s older local benchmark harness explicitly selects `libs/sky130_hd_usable.lib`.
- This isolated flow targets the requested full `sky130_fd_sc_hd__tt_025C_1v80.lib`. Yosys elaborates RTL and maps the flop cells. EvoHDL maps all combinational cones. The Yosys comparison uses default ABC Liberty mapping on the same cones. The cut-point proof applies to all primary outputs and register inputs, with 1,598 matched state cells and a common resolution of RTL don't-cares. The supplemental direct Yosys `equiv_induct` attempt on the EvoHDL netlist reached its time limit.
- OpenLane imports the proven mapped netlist. The handoff binds standard-cell tie and feedthrough buffer instances before floorplanning. The isolated entry point also adapts pin placement and mid-PnR timing analysis to the installed OpenROAD API.

The execution used Ubuntu WSL2 with 3,581 MiB of guest RAM and 4,096 MiB of live swap. The OpenLane 2.3.10 Python wheel reused the locally installed SKY130A PDK at revision `8afc8346a57fe1ab7934ba5a6056ea8b43078e71` and cached physical-design tools. After the workspace disk guard stopped the earlier routes, the generated run directory moved to E: and the router began saving per-iteration OpenDB checkpoints.

The first stream-out comparison found five EvoHDL and three baseline polygons, all on SKY130’s top-level placement and routing boundary layer `235/4`. Magic emitted that marker at twice the DEF die size. The isolated stream-out step checks for that specific rectangle and replaces the top-level marker with the DEF boundary. OpenLane then runs the full stream comparison, DRC and LVS from each routed checkpoint.

Magic DRC and KLayout DRC check the streamed layout. Netgen LVS compares the powered netlist with Magic’s extraction from the routed DEF and LEF views. This single-corner core implementation still has open OpenROAD antenna markers. [OpenLane signoff checks](https://openlane2.readthedocs.io/en/stable/getting_started/newcomers/index.html#signoff-steps)

## Reproduce

```bash
bash tapeout_picorv32/bootstrap.sh
bash tapeout_picorv32/run_synthesis.sh
export EVOHDL_NATIVE_LIB="$PWD/tapeout_picorv32/.work/native/evohdl_native.so"
python tapeout_picorv32/synthesize.py --arm evohdl --work tapeout_picorv32/.work/evohdl --check-native-cec
python tapeout_picorv32/synthesize.py --arm abc_liberty --work tapeout_picorv32/.work/abc_liberty --check-native-cec
python tapeout_picorv32/place_route.py --pdk-root /path/to/pdk --run-tag evohdl
python tapeout_picorv32/place_route.py --pdk-root /path/to/pdk --arm abc_liberty --run-tag abc_liberty
python tapeout_picorv32/report.py --evo-tag evohdl --abc-tag abc_liberty
```

The cached-tool launcher supports an external runs disk through `PICORV32_RUNS_DIR`. A detailed-routing restart uses the original DRT `state_in.json` with `--resume-state` and `--from-step OpenROAD.DetailedRouting`. Pass a saved `drt_iter*.odb` through `--router-checkpoint` to reuse detailed routing from that iteration. [OpenROAD detailed-routing reference](https://openroad.readthedocs.io/en/latest/main/src/drt/README.html)

- EvoHDL GDSII is `C:\Users\ACER\OneDrive\Desktop\chip\tapeout_picorv32\runs\evohdl_signoff_final\final\gds\picorv32.gds` with SHA-256 `012b3f5f09cf5cd1ad9082e0406b17b992dcd51abb95bb1ebdd566bb639b0f80`.
- Yosys + ABC GDSII is `C:\Users\ACER\OneDrive\Desktop\chip\tapeout_picorv32\runs\abc_signoff_final\final\gds\picorv32.gds` with SHA-256 `7789e8a74de351975dad3b9bb55bfe7aca7488ee2fef74c2503f5ea8581e5f02`.
- EvoHDL post-route IR analysis reported connected power nets `VPWR`, `VGND`. The table retains the earlier power-grid checker metric.
- EvoHDL routing-through-signoff checkpoint invocation peaked at 2,096.009 MB RSS.
- Yosys + ABC post-route IR analysis reported connected power nets `VPWR`, `VGND`. The table retains the earlier power-grid checker metric.
- Yosys + ABC routing-through-signoff checkpoint invocation peaked at 1,138.889 MB RSS.

<!-- evohdl-batch-b -->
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

KLayout’s standalone SKY130 LVS deck stalled during connectivity extraction in both hierarchical and flat modes. The bridge uses Magic to extract transistor-level SPICE directly from the final GDS and runs KLayout in batch mode to compare it with the foundry schematic. Netgen independently matched both GDS-extracted circuits. The Netgen reports are under `build/v2-batch-b/picorv32/magic_gds_lvs.rpt` and `build/v2-batch-b/abc/magic_gds_lvs.rpt`.

The PicoRV32 formal check held scan enable low. The mapped scan netlist contains 1,597 scanned bits across 8 chains. PicoRV32 retiming reported `no eligible improvement within verified retiming windows`.

Native SPEF feedback reported `PASS` with 7531 matched nets and 43.2391018 ns setup slack.

The Batch B GDSII and nominal SPEF are retained under `build/v2-batch-b/picorv32/` or the recorded physical run directory.
