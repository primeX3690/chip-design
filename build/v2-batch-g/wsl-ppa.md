# Batch G PicoRV32 PPA

| PDK | Area Δ | Frequency Δ | Power Δ | Post-map LEC | Triple win |
|---|---:|---:|---:|---|---|
| sky130 | — | — | — | Blocked | Unmeasured |
| nangate45 | — | — | — | Blocked | Unmeasured |
| asap7 | — | — | — | Blocked | Unmeasured |

- sky130 · ValueError: clock-gating proof returned NOT_EQUIVALENT
- nangate45 · ValueError: DFF_X1 has a connected complementary output
- asap7 · ValueError: DFFHQNx1_ASAP7_75t_R has no scalar rising-edge timing view

Both arms use the same Liberty and ideal-clock statistical power model.
Deltas are measured against Yosys+ABC.
