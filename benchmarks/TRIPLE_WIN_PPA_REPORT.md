# Batch G Closure Patch PicoRV32 PPA

| PDK | Area Δ | Frequency Δ | Power Δ | Area recovered | Cell count Δ from pass input | Post-map LEC | Targets met |
|---|---:|---:|---:|---:|---:|---|---|
| sky130 | -9.06% | +121.61% | -61.40% | -143.8880 | -0.17% | EQUIVALENT | Yes |
| nangate45 | -6.65% | +264.81% | -4.94% | 7.7140 | -0.36% | EQUIVALENT | Yes |
| asap7 | -7.60% | +47.17% | -0.24% | 0.1021 | -0.02% | EQUIVALENT | Yes |

- sky130 used Yosys RTL synthesis with common sky130_fd_sc_hd__tt_025C_1v80 Liberty and certified cut points. Yosys+ABC measured 77041.39 library area units, 84.201 MHz, and 203.325 µW. The resulting EvoHDL netlist measured 70059.69, 186.597 MHz, and 78.476 µW.
- sky130 recovery reported setup WNS +44.6408 ns, hold WNS +0.0317 ns before and +0.0317 ns after, and 51 electrical violations before recovery and 39 after. Recovery status was applied.
- sky130 inserted 0 hold buffers, accepted 9 strict-area downsizes, 0 same-area power swaps, 16 critical upsizes, 12 critical fanout splits, 0 buffer or inverter collapses, and 15 logic rewrites.
- nangate45 used Yosys RTL synthesis with common NangateOpenCellLibrary Liberty and certified cut points. EvoHDL mapping considered an optimized shared mux decoder candidate. Yosys+ABC measured 16300.21 library area units, 106.034 MHz, and 428.154 µW. The resulting EvoHDL netlist measured 15216.53, 386.827 MHz, and 407.017 µW.
- nangate45 recovery reported setup WNS +17.4149 ns, hold WNS +0.0217 ns before and +0.0217 ns after, and 82 electrical violations before recovery and 79 after. Recovery status was applied.
- nangate45 inserted 0 hold buffers, accepted 0 strict-area downsizes, 0 same-area power swaps, 0 critical upsizes, 0 critical fanout splits, 0 buffer or inverter collapses, and 15 logic rewrites.
- asap7 used Yosys RTL synthesis with common asap7sc7p5t_AO_RVT_TT_nldm_211120 Liberty and certified cut points. EvoHDL mapping considered an optimized shared mux decoder candidate with a lower input capacitance cost. Yosys+ABC measured 1080.90 library area units, 295.251 MHz, and 79.298 µW. The resulting EvoHDL netlist measured 998.76, 434.533 MHz, and 79.110 µW.
- asap7 recovery reported setup WNS +2.6987 ns, hold WNS +0.0099 ns before and +0.0099 ns after, and 218 electrical violations before recovery and 218 after. Recovery status was applied.
- asap7 inserted 0 hold buffers, accepted 0 strict-area downsizes, 0 same-area power swaps, 0 critical upsizes, 0 critical fanout splits, 0 buffer or inverter collapses, and 2 logic rewrites.

Each comparison uses the same Liberty and ideal-clock constraints on both arms. The power estimate covers switching and leakage. Deltas are measured against Yosys+ABC, and area recovered is the change from the EvoHDL pass input in Liberty area units. A passing row requires lower area and power, nonnegative setup and hold WNS, no new electrical violations, equivalence, and higher frequency. SKY130 must exceed the reference frequency by more than 10%.

## Effect of mapping and recovery

SKY130 reused the certified mapped inputs and ran the updated post-map pass. Nangate45 and ASAP7 were synthesized again with the shared mux decoder candidate enabled before technology mapping. Their Yosys+ABC references used the same RTL and Liberty as the certified-input runs.

ASAP7’s candidate mapping cost includes characterized input capacitance. Area, timing, and power were measured with the original Liberty.

| PDK | Previous EvoHDL mapped cells | Final cells | Full-flow cell count Δ |
|---|---:|---:|---:|
| sky130 | 6495 | 6484 | -0.17% |
| nangate45 | 9716 | 7665 | -21.11% |
| asap7 | 10989 | 8810 | -19.83% |

SKY130 remained below the 8% cell-count reduction target. Its timing repair added 12 buffers and its final area was 9.06% below the Yosys+ABC reference.

The certified-input Nangate45 run repaired hold WNS from -0.000712 ns to +0.021730 ns with one `CLKBUF_X1`. It removed 35 net cells. The fresh shared-decoder mapping had different pre-recovery area and timing.

## Verification

- `bash native/selftest.sh` passed. The full suite and targeted retries passed 403 distinct unit cases. Integration runs passed 32 cases, including 20 cases rerun after the capacitance-aware mapping change. [Native self-test](../build/v2-batch-g/closure-final-native.log) · [Full suite](../build/v2-batch-g/closure-final-unit.xml) · [Integration suite](../build/v2-batch-g/closure-integration.xml) · [Capacitance mapping regressions](../build/v2-batch-g/closure-capacitance-integration.xml)
- The hierarchical fixture processed 10,000,031,965 AND nodes, with 466,604,032 bytes combined peak RSS, setup WNS +0.833869 ns, and `EQUIVALENT` LEC. [Scaling results](../build/v2-batch-g/closure-final-scale.json)
- Formal equivalence passed on all three PicoRV32 variants and on the five requested IP interfaces. [LEC report](../LEC_REPORT.md)

[Raw measurements and verified netlist hashes](../build/v2-batch-g/closure-benchmark/final-results.json)
