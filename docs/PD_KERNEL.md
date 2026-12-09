# Native physical-design kernel (`evohdl.pd`)

From-scratch place & route replacing nextpnr/OpenLane in the native flow. numpy only. Run:

```
python -m evohdl.pd designs/seed/prime_alu32.v --top prime_alu32 --out-dir pnr_out
# real library / process numbers:
bash scripts/fetch_sky130_lib.sh
python -m evohdl.pd designs/seed/prime_alu32.v --lib libs/sky130_fd_sc_hd__tt_025C_1v80.lib --tech config/tech_sky130.json
```
Outputs: `<top>.def` (DEF subset with placed components, pins, nets and global-route segments), `<top>_netlist.v`,
`<top>.svg`, `<top>_report.json`. Exit code is non-zero if any check fails or equivalence is NOT_EQUIVALENT.

## Pipeline
RTL -> `evohdl.eda` (elaborate, optimize, techmap, equivalence check) -> `pd.design` (rows/sites, IO pads) ->
`pd.place` (quadratic placement with look-ahead spreading, Abacus-style row legalization, swap-based detailed placement)
-> `pd.route` (2-layer gcell maze router, PathFinder negotiated congestion) -> `pd.extract` (wire C, lumped Elmore delay)
-> `eda.sta.analyze(..., parasitics)` -> `pd.check` (placement legality, overflow, open nets, LVS-lite on the written DEF).

## Measured on this release (generic tech, `libs/tiny_generic.lib`)
| design | cells | HPWL vs random legal placement | route | checks |
|---|---|---|---|---|
| mul8 | 444 | 0.20x | 0 overflow after 2 iterations | clean |
| prime_alu32 | 1721 | 0.21x | overflow 1242 -> 0 in 5 iterations, ~67 s CPU | clean |
`prime_alu32` equivalence is SIM_ONLY (the in-house SAT solver gave up inside its conflict budget) -- not a proof.

### Real sky130_fd_sc_hd (libs/sky130_hd_usable.lib, config/tech_sky130.json), final flow
`python -m evohdl.pd designs/seed/prime_alu32.v --top prime_alu32 --lib libs/sky130_hd_usable.lib --tech config/tech_sky130.json --period 12`
(41.6 s end to end): 1228 cells, 6194.7 um^2 (Yosys+ABC: 5886.9), core 106.3 x 106.1 um, 1296 nets routed, overflow 0 (6 iterations), wirelength 37,061 um,
4161 vias; placement / open-net / LVS-lite checks clean. STA (ideal clock, generic wire RC): minimum period 8.38 ns ideal -> 8.58 ns with extracted
parasitics. Timing here is a model, not signoff.

## What it is not (read before quoting numbers)
- **Global routing only.** No track assignment, no detailed routing, no foundry DRC, no antenna, no density rules.
- Pins are at cell centres; cell widths derive from library area (`Tech.area_unit_um2`), not from LEF geometry.
- No clock-tree synthesis (ideal clock), no hold fixing, no buffering/resizing, no power grid / IR drop.
- Wire RC uses generic parameters unless `--tech` is given; delay is a lumped Elmore estimate (pessimistic for fanout).
- LVS-lite compares the written DEF against the netlist; it is not a layout-vs-schematic against extracted geometry.
- Not benchmarked against OpenROAD/OpenLane results; do not claim parity until `scripts/run_head_to_head.sh` style
  comparisons exist for placement/route too.
