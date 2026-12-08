# v10 — native choice networks, per-node Pareto DP, ODC pruning, Yosys-JSON hierarchy, 10M-gate streaming

All three phases are implemented in C++17/Python and verified. 298 unit tests pass (`tests/unit/test_*.py`, run with a minimal runner
because real pytest could not be installed offline; they are ordinary pytest files), plus `sh native/selftest.sh`.
Numbers: 1-core / 4 GB sandbox.

## Phase 1 — native structural choices (`native/choice.hpp`, `native/map.hpp`)
* **Builder** (`build_choice`): merges the AIG variants into one graph, finds candidate equivalents by 512-pattern simulation signatures, **proves** them with the
  windowed SAT engine (member recorded only after UNSAT), keeps ≤4 candidates per signature class and ≤`max_members` members per representative. No node cap
  (SAT cone bounded by `max_cone`; an oversized proof is UNKNOWN = not merged = sound). Class links are sparse side tables (reps ≪ nodes), so the packed
  arena stays at 13.7 B/node (a deviation from "pointers inside the arena", chosen so choices cost nothing per node).
* **Class-aware mapper**: cuts of the representative *and of every member* are merged (member phase flips the cut function); class order is an exact port of the
  Python `_validate_members` / `_class_order` (same DFS, same tie-breaks). `map_aig` takes a `ChoiceMembers` table; the Python reference stays and is used for
  `EVOHDL_NATIVE=0`.
* **Parity (bit-identical)**: native builder vs Python builder — identical merged graph *and* member table on mul8, alu_basic, prime_alu32, epfl_router;
  native vs Python class-aware mapper — identical area / cell count / cell histogram for area and delay objectives on a 3-copy prime_alu32 farm with hundreds
  of real classes. 100 000+ AND designs have no Python reference (it is capped), so they are checked by LEC.
* **Bug found and fixed (both implementations)**: a representative edge closing a cycle through *member* edges raised "combinational cycle in the representative
  network" (the Python mapper did too, and the flow silently dropped all choices). Now the latest member edge on the cycle is dropped; Python and C++ identically.
* **Scale** (prime_alu32 ×62 copies, 4 real structural variants of ≈131–143 k ANDs each): build 4.5 s (Python reference: ~70× slower on a 25 k graph), 8 680 members,
  map 21.8 s, area **−3.90 %** vs the best single variant, **LEC EQUIVALENT** (70 s). mul128 (129 664 ANDs): builder 6.3 s, map 8.9 s, no members (the generated multiplier's
  variants are structurally identical, +0.00 %), the mapped result is identical to the single-structure mapping, so its correctness rests on the same monolithic LEC that did not finish for a 130 k multiplier (see Phase 2); the 125 k-AND farm above is the SAT-proven 100 k+ case. The 12 000-AND cap in `flow.py` is gone when the kernel is available.

## Phase 2 — per-node Pareto DP + ODC
* **Pareto DP** (`pareto_k`, `EVOHDL_PARETO_K`, used by `--ppa-mode balanced|delay`): every (node, phase) keeps ≤K non-dominated (area-flow, arrival) points; candidate points are
  built from the cheapest fanin points under a common arrival threshold; inverter bridges; backward pass pushes required times from the roots and each demanded key takes its
  cheapest point meeting its required time; 2 further rounds with re-estimated fanouts; then the usual exact-area recovery against the same required time; then (flow) C++ LR sizing.
  `pareto_k=0` keeps the old relaxed-required-time recovery (the legacy parity tests need it).
* mul8 / sad4 at slack 0: Pareto DP vs legacy — mul8 area 2464.9 vs 2493.6, period 5.251 vs 5.346; sad4 area 1788.0 vs 1886.8, period 3.603 vs 3.982.
* Frontier (STA period ns → area), every point LEC EQUIVALENT: mul8 5.25→2465 … 7.07→1763 (−28 % area for +35 % period); sad4 3.60→1788 … 4.38→1572.
  A single run is not strictly monotone in the nominal-delay slack (heuristic + delay proxy), so `pareto.frontier()` returns the non-dominated set, which is monotone by
  construction (tests assert it). mul48 (17,904 ANDs, 3 slacks): frontier monotone, every point **SAT-LEC EQUIVALENT**. mul128 (129,664 ANDs): frontier monotone (period 290.7 → 345.0 → 386.1 ns-proxy units, area 549,890 → 533,617 → 526,213), but only checked by 4096-pattern simulation (no mismatch): a monolithic SAT proof of a 130 k-AND multiplier did not finish in >10 min here (the 1.1 M multiplier is proven formally through the partitioned cut-point LEC instead).
* **ODC pruning** (`native/odc.hpp`, `native.run_pass(aig, "odc")`): exact window ODC, ≤6 leaves, cone depth ≤3, candidates constant / leaf literal / AND of two leaf literals,
  disjoint-cone locking for compatibility. Sound (SAT-checked in the selftest and per design). Honest gain: large on raw redundant logic (prio16 88→69 ANDs, epfl_ctrl 174→158) but
  only **−5 ANDs in total (9726→9721)** on already-optimised benchmark designs — the existing rewrite/resub/fraig pipeline already removes what a ≤6-leaf window can see. Off by default.
* Ignored as instructed: MAJ3 / FA matching (`maj3_1` is already used; `fa`/`ha` are not in the SKY130 lib).

## Phase 3 — Yosys-JSON hierarchy, ILM, 10M streaming
* `evohdl/yosys_hier.py`: loads multi-module Yosys JSON (offline), module dependency DAG (bottom-up, cycles rejected), structural + Liberty-hash module signatures,
  bit-blasts gate cells and a word-level subset (`$add $sub $mul $eq $lt … $shl $mux $reduce_*`), stamps **leaf modules as C++ templates** (`evo_aig_stamp`), partitions the flat
  AIG into one block per instance / own-logic run (ids increase in creation order ⇒ acyclic), synthesises each unique block once, stitches, proves with the **formal cut-point LEC**,
  and returns per-block ILM (input pin caps, output arrival, cells/area) plus a JSON certificate. Fixture: `tests/fixtures/hier_adders.json` (generated by `tests/unit/yhier_fixture.py`).
  Fixture result: 33 module instances, 24 stamped leaf blocks, 27 partition blocks → 13 unique, cut-point LEC EQUIVALENT, word-level cells match Python integer semantics.
  Flops / memories / `$div $mod $pow $pmux` raise `Unsupported` with the cell name.
* `scripts/scale_10m.py` + `evohdl/eda/streaming.py`: blocks are generated **directly in the C++ arena** (`evo_gen_csa`: n×n carry-save array multiplier row blocks), hashed, synthesised only
  when new, SAT-proven, emitted as modules of a **hierarchical Verilog** netlist and freed. `python scripts/scale_10m.py --gates 10000000`:

| design | AND nodes | instances | unique modules | runtime | peak RSS | proof |
|---|---|---|---|---|---|---|
| SoC: 4 782 × MAC16 | 9,999,162 | 4,782 | 1 | 1.0 s | 157 MB | block LEC EQUIVALENT + end-to-end simulation vs `a*b+c` |
| flat 1003×1003 multiplier | 10,050,040 | 169 | 4 | 12.9 s | 293 MB | block LEC EQUIVALENT + end-to-end simulation vs integer `a*b` |

**Caveats (read these):** the speed comes from dedup — both designs are highly regular (a 10M-AND *irregular* design would need ~10M-AND worth of unique synthesis). At 10M the stitching is
verified by a structural net audit and by **random end-to-end simulation against integer arithmetic, not by a formal global proof**; the formal cut-point LEC (`scripts/bench_scale.py`,
`verify=cutpoint`) was run to 1.1M ANDs. Peak RSS is the benchmark's own, with no Python AIG generator; the 8/16-core `--jobs` speed-up is not measurable here (and the unique-block count is tiny).
Run locally: `python scripts/scale_10m.py --gates 10000000` prints `PEAK_RSS_MB`, `RUNTIME_S`, `CUTPOINT_LEC`.

## Other fixes found on the way
* native STA `TLib` cache key now covers timing tables (an SS-corner library could silently reuse the base library's tables).
* sparse block ids in the partitioned flow (cut-point LEC / instance naming assumed contiguous ids).
* `to_native` rejects malformed graphs instead of corrupting the heap.

## Not done / open
* Yosys is not installed here: the JSON path is tested with a synthetic fixture that follows the `write_json` schema, not with output of a real Yosys run.
* No formal global proof at 10M (see caveat); no OpenPiton / PicoRV32 arrays; sequential designs in the scale / hierarchy flows.
* ODC gains on already-optimised designs are negligible.
