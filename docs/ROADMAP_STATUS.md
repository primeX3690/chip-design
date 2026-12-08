> **v10 update:** see `docs/V10_CHOICES_PARETO_HIER.md` — native choice builder + class-aware mapper, per-node Pareto DP, ODC pruning, Yosys-JSON hierarchy, 10M streaming are done.
>
> **v9 update:** see `docs/V9_SCALE_AND_PPA.md` — determinism fixed, packed AIG, C++ STA + Lagrangian sizing, Pareto sweep, multilevel partitioning, 1M-gate partitioned flow done; choice-builder port and MIG/MAJ3 matching still open.

# Roadmap status after the C++ kernel pass (v8)

## Done in this pass (measured; see `docs/NATIVE_KERNEL_RESULTS.md`)
* C++17 kernel for the hot loops (AIG/rewrite/refactor/resub/balance, SAT sweeping, CEC, technology mapper, netlist->AIG,
  switching-activity simulation); Python stays as reference (`EVOHDL_NATIVE=0`). Tests: `tests/unit/test_native_kernel.py`.
* 50k+ gate designs run end to end and are formally verified: `lg_mul96` (82k ANDs), `lg_mac96` (83k), `lg_mulsum64` (73k),
  `mul128` (146k ANDs, 66k cells, 43 s, 0.85 GB).
* Faster, wider equivalence checking (windowed SAT sweeping, counterexamples re-simulated): mul128 miter in <1 s.
* Remap "chains" (restarts from jittered mappings) + more remap iterations; jobs=1 and jobs=N give identical results.
* FM hypergraph partitioner (`evohdl/eda/partition.py`): ~39% fewer cut nets than the topological split, <=6% imbalance.
* Head-to-head vs recorded Yosys+ABC on the repo's SKY130 library: 19/23 designs smaller, mean -5.6%
  (largest losses: popcnt16 +0.35%, prime_alu32 +0.66%).

## Already in the repository before this pass (not re-done)
Brent-Kung / Han-Carlson / Kogge-Stone adder generators (`elaborate.py`), fanout/flat wire models and multi-corner STA (`sta.py`),
Elmore RC, NPN-orbit matching (`techmap.py`), Yosys-equiv LEC bridge, OpenLane integration, shared-ALU variant, selector trees.

## Not done (needs work, in rough priority)
1. Lagrangian-relaxation / convex gate sizing against NLDM tables (current sizing is greedy; STA/sizing are still Python).
2. Native choice-network builder + choice-class mapping (still Python, used up to ~12k ANDs).
3. MIG (majority-inverter) representation / MAJ3 matching for the popcnt16 and carry-chain gap.
4. Pareto (area, delay) DP technology mapping and supergates.
5. Multi-level (coarsening) partitioning and partition-parallel optimisation for 1M+ gates; no 1M-gate run was attempted.
6. ML selector retraining on EPFL/ISCAS data (needs the benchmark files + a multi-core machine for data collection), GNN/RL,
   natural-language copilot layer - none started.
7. ASAP7 / GF180MCU runs (needs those Liberty files; no network access to them from the sandbox was verified).
8. Multi-core wall-clock measurement (--jobs 4/8/16): needs a multi-core machine; the sandbox had 1 vCPU.
