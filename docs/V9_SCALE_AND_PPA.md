# v9 — determinism, packed AIG, C++ STA + Lagrangian sizing, Pareto mapping, multilevel partitioning, 1M-gate flow

Everything below was built and measured in this round. Numbers are from a 1-core / 4 GB Linux sandbox (so `--jobs N` shows **no**
speedup there — measure that on your own machine with the one command at the bottom). Items that are **not** done are listed in §9.

## 1. Non-determinism ("chaotic remap") — root cause found and fixed
`jobs=1` and `jobs=2` gave different netlists for `epfl_router` (area 590.566 vs 593.069) in fresh processes. It was **not** pointer hashing
or `unordered_map` order (the C++ kernel only ever *looks up* its hash maps; partitioner/mapper ties are broken by index). It was a
**history-dependent cache** in `evohdl/eda/native.py`: `_maplib_for` keyed the native map library on *cell names only*, so every
area-jittered copy of the library (used by the remap chains / perturbation) silently reused the per-function picks of whichever copy was
built first. Which copy was first differed between the sequential path and the fork pool.
Fixes: content-hash key (cell set + areas + nominal delays + K + inverter), bounded deterministic LRU (24), and `_cell_tt` no longer keys on
`id(lib)`. Result: `scripts/determinism_check.py` (fresh process per run, `PYTHONHASHSEED` × `--jobs` cross-product) — **8 designs
(epfl_router, add16, popcnt16, fsm_seqdet, alu_basic, mac_top, prime_alu32, epfl_ctrl) × 4 runs: ALL DETERMINISTIC, bit-identical netlist + AIG.**
Honest side effect: the old numbers benefited from the stale picks. Router is now 599.325 (was 590.566; Yosys 626.85 → still −4.4 %),
popcnt16 now 364.099 (was 357.9-ish; Yosys 357.84 → +1.75 %, not +0.35 %). Refreshed (deterministic) head-to-head vs the recorded Yosys+ABC numbers, SKY130 (`benchmarks/reports/h2h_sky130_native_v9.jsonl`): **23 designs, all EQUIVALENT, mean −5.37 % area, 19 strictly better, 2 ties (parity32, mux32), 2 worse (popcnt16 +1.75 %, prime_alu32 +1.72 %)**; epfl_priority not re-run (454 s). Yosys numbers are the previously recorded ones, not re-run here.

## 2. Packed flat AIG (`native/aig.hpp`)
8 bytes/node (`f0`,`f1`; kind folded into the two words) + open-addressing strash (linear probing, ≤80 % load, ×1.5 growth, multiply-shift
addressing) ⇒ **13.7 B/node at 1 M and 10 M nodes** (limit 16). O(1) LIFO rollback is exact (tested: table bit-identical after rollback).
`sh native/selftest.sh` builds and runs the standalone C++ test. 10 M nodes ≈ 137 MB.

## 3. C++ STA + sizing (`native/sta.hpp`, `evohdl/eda/native_sta.py`)
* STA is an exact port of `sta.analyze` (NLDM, rise/fall, unateness, flops): **parity to 1e-9 on 10 design/period combinations incl. sequential**.
* **Bug found:** the Python greedy sizer (`sizing.size_for_timing`) never swapped a cell — it keyed stage delays by cell *type* and looked them
  up by *instance* name (`swaps: 0` on every design). All earlier "delay-objective" results therefore had no sizing. Fixed (`PathStep.inst`).
* Lagrangian-relaxation sizer: multipliers λ_g ← λ_g·exp(−η·slack/T), local refinement per gate (area + λ·Δarrival + fanin-driver load effect),
  best feasible snapshot, exact greedy polish, slack-bounded batched downsizing with STA verification/rollback. `EVOHDL_SIZER=lr|greedy|python`.
* Measured (SKY130, delay-mapped): sad4 period −5.9 % (greedy −5.6 %), add32 −1.1 % for +0.4 % area, mul32 −1.1 % where exact-trial greedy finds
  **0** improving swaps (many equal-critical paths). The C++ greedy equals the fixed Python greedy swap-for-swap and is orders of magnitude faster.
  Sizing gains are small on this library: depth is set by the mapped structure, which is what §4 trades.

## 4. Pareto (area, delay) mapping (`map.hpp`, `evohdl/eda/pareto.py`)
The mapper maps for minimum nominal delay and runs exact-area recovery against required time `D_min·(1+slack)` (or an absolute target); sweeping
`slack` walks the frontier. mul8: **−25 % area for +13 % STA period**; sad4: −14.5 % area for +8.7 %. This is *required-time-relaxed
area recovery on the delay-optimal cover*, **not** a per-node Pareto-set DP (see §9). The mapper's nominal delay is a proxy; `ParetoPoint.sta_period`
is the real NLDM number and dominated points are flagged.

## 5. Multilevel acyclic partitioning (`native/partition.hpp`)
Coarsen (windowed heavy-connectivity matching) → prefix split → project + directed refinement at every level → balance pass. Block id is monotone along
every wire (quotient DAG), so blocks can be optimised independently and stitched without combinational loops (the older FM k-way did not guarantee that:
342–354 violations on a MAC farm). Measured: cut 7–38 % below the contiguous split, imbalance ≤ 14 %, 0 acyclicity violations, 330 k ANDs in 0.3 s.

## 6. Partitioned scale flow with hierarchical dedup (`evohdl/eda/scale.py`)
Components → (multilevel split if too big) → per-block AIGs → **structural-signature dedup** → C++ optimise/map once per unique block → stitch →
verify. Peak RAM is set by the block size, not the design size.

| design | ANDs | blocks (unique) | cells | flow time | peak RSS | LEC |
|---|---|---|---|---|---|---|
| 373×373 multiplier | 1,108,929 | 20 (20) | 795,747 | 64 s | 2.0 GB* | every block SAT-proven EQUIVALENT + stitched-netlist simulation |
| 484 × MAC16 (repeated module) | 1,012,044 | 484 (**1**) | 663,080 | 11.5 s | 1.3 GB* | same |
\* includes the Python process that *generates* the AIG; the flow itself holds ≈ 15 MB of packed AIG per 1 M nodes plus one block.

Verification is **compositional**: each unique block is proven (SAT) equal to its mapped netlist; wiring is checked by a random-simulation of the whole
stitched netlist (evidence, not proof). `--verify both` adds the global SAT-sweeping miter — exact, but on a 36 k-AND multiplier it took 67 s versus 14 s for
all blocks, so it is not usable at 1 M. Cost caveat: partitioning loses cross-boundary optimisation; compare `max_block_ands` settings for your design.

## 7. Multi-PDK
* **Gap fixed:** the Liberty parser ignored `time_unit` / `capacitive_load_unit`; an ASAP7-style ps/fF file produced numbers ~1000× off. Now normalised to ns/pF at parse time.
* `scripts/make_multicorner_lib.py` writes SS/FF corners and GF180-like (ns/pF, ×area) and ASAP7-like (ps/fF) variants of the SKY130 lib;
  `tests/unit/test_multi_pdk_units.py` checks unit normalisation, corner scaling through STA, and C++/Python STA agreement. These are **synthetic stand-ins**
  — the real GF180MCU/ASAP7 `.lib` files were not available offline; you said you will run those locally.
* `scripts/fetch_benchmarks.py` downloads the EPFL suite when online and otherwise writes generated multiplier / MAC-farm / adder-tree `.aag`.

## 8. One command on your laptop
```
python scripts/bench_scale.py --ands 1000000 --jobs 1 4 8        # 1M-AND multiplier; add --kind mac_farm for the dedup case
```
Prints time, speed-up vs `--jobs 1`, **peak RSS**, cells/area, block-LEC, stitch-simulation, and whether all jobs counts produced the *bit-identical* netlist.
Use `--verify both` only for ≤ ~100 k ANDs. (`--jobs > 1` needs `fork`: Linux/macOS/WSL; native Windows runs serially.)

## 9. Not done (and why)
* **Native C++ choice-network builder (12 k-AND cap):** not ported. The builder alone is useless without a *class-aware* native mapper (merging member cuts into
  the representative with class-level topological order / cycle breaking, ~400 lines in `map.hpp` + parity tests); the Python mapper is the real limit. The 12 k cap stands.
* **MIG / MAJ3 matching** for popcnt16 / prime_alu32: not done — no evidence-backed implementation yet; with the determinism fix popcnt16's gap vs the recorded Yosys number is +1.75 %.
* **True per-node Pareto-set DP:** replaced by the frontier sweep in §4.
* **Hierarchy from RTL:** dedup works on structure (components / explicit `part=`); instance boundaries from elaboration are not wired in.
* Not run here: Yosys re-run (not installed), real GF180MCU/ASAP7, 8/16-core speed-up, OpenLane DRC/LVS, sequential designs in the scale flow, 10 M-gate run (RAM of the sandbox).


## 10. Formal hierarchical cut-point LEC (added after the first v9 cut)
`run_scale_flow(verify="cutpoint")` (now the default of `scripts/bench_scale.py`) replaces the random-simulation stitch check by a SAT proof.
Cuts sit only on block boundaries (cross-block reads); per block, A_b (original nodes) vs B_b (cells of the final stitched netlist) is proven by the
C++ SAT-sweeper over shared free inputs; the top level (output inverters/aliases) has its own miter; identical (A_b, B_b, wiring) triples are proven once.
A first version that also cut *inside* blocks gave false NOT_EQUIVALENT (the mapper re-derives internal signals) -- fixed. A deliberately mis-wired
netlist is rejected (`test_cutpoint_lec_is_formal_and_catches_wiring_bugs`).

| design | ANDs | blocks (unique proofs) | flow time | cut-point LEC | peak RSS* | result |
|---|---|---|---|---|---|---|
| 484 x MAC16 | 1,012,044 | 484 (1) | 19.2 s | 5.6 s | 698 MB | FORMAL_EQUIVALENT |
| 373x373 multiplier | 1,108,929 | 20 (20) | 159.7 s | 35.8 s | 1460 MB | FORMAL_EQUIVALENT |
\* includes the Python process that generates the AIG. 1-core sandbox; netlist hash identical to the earlier runs.

## 11. Local validation suite and PPA modes
`benchmarks/run_local_validation.py` (h2h vs fresh Yosys on 3 PDKs x area/balanced/delay, scaling + RAM targets, OpenLane hook) and
`evohdl synth --ppa-mode area|balanced|delay`. Not executable in the sandbox: Yosys, OpenLane, real GF180/ASAP7 libs. The OpenLane hook is unverified.
Evidence note: `maj3_1`/`xor3_1` exist in the SKY130 lib and are already matched (popcnt16 uses 5x maj3_1); `fa`/`ha` are absent from the usable lib,
so the popcnt16 / prime_alu32 gap is not a missing-MAJ3 problem.

## 12. Still open
Native choice-network builder + class-aware mapper; per-node Pareto-set DP; ODC pruning; RTL-hierarchy (Yosys JSON) instance boundaries / ILM; real PicoRV32 /
OpenPiton arrays; 10M-gate run.
