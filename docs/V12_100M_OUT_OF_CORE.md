# v12 - out-of-core 100M-gate flow (tile store, ILM, hierarchical cut-point LEC, power-aware PPA, AVX2, AI tuner)

One command: `python3 scripts/scale_100m.py --mode both` (Mode A hierarchical SoC, Mode B 200 distinct 500k-AND tiles).
Needs the C++ kernel (`sh native/build.sh`); `EVOHDL_NATIVE=0` keeps every old flow untouched (the harness then exits 2).

## What was built (files)
| Area | Files |
|---|---|
| Disk-backed tile store + recycled arenas | `native/tile_store.hpp/.cpp`, `native/sha256.hpp` |
| Interface Logic Models + ILM global STA / boundary sizing | `native/ilm.hpp/.cpp`, `native/cover.hpp` |
| Power model, activity, power-aware mapper + LR sizer | `native/power.hpp`, `map.hpp` (PowerCtx), `sta.hpp` (SizePower, power_report) |
| Hierarchical cut-point LEC | `native/hlec.hpp/.cpp` |
| AVX2 kernels with scalar fallback | `native/simd.hpp` |
| Tile pipeline + Mode A/B drivers, generators | `native/tile_flow.hpp/.cpp`, `native/tilegen.hpp` |
| Python glue, tuner, harness | `evohdl/eda/native_hier.py`, `evohdl/ai_tuner.py`, `scripts/scale_100m.py` |
| Tests | `tests/unit/test_v12_scale100m.py` (15), `native/selftest.cpp` (+5 groups) |

`*.cpp` files in `native/` are implementation units included by `api.cpp` (single-translation-unit build, so every old build command still works).

## Task 1 - out-of-core tile store
* `TileStore`: append-only file, each record (mapped netlist, ILM shell, proof certificate, top-level) is **serialised straight into an `mmap` window**
  (zero copy), then SHA-256'd, `msync`ed, evicted (`posix_madvise(POSIX_MADV_DONTNEED)` **plus** Linux `madvise(MADV_DONTNEED)` - glibc makes the POSIX call a
  no-op) and unmapped. Windows path: `CreateFileMapping` / `FlushViewOfFile` / `UnmapViewOfFile`, `DiscardVirtualMemory` on arenas - **written, not compiled or tested here**.
* Thread-safe: space reserved under a mutex, payload written outside it, so `--jobs N` workers write tiles concurrently. Crash recovery rescans record headers.
* Measured: 24 x 8 MB (and 40 x 20 MB) records written by 4 threads grow RSS by < 1 MB; flipped byte -> `verify` fails.
* `ScratchArena` (thread-local bump allocator, `reset()` per tile): the cover-extraction and ILM-extraction scratch arrays come from it -> no heap allocation for them after warm-up.
  **The legacy mapper / STA / sizer / SAT-sweeper still use `std::vector`; "zero per-tile heap allocation" is NOT true for them.** Their memory is bounded per tile and returned with `malloc_trim`.
* Mapper memory was cut ~2.45 -> ~2.0 KB/AND (chunked pools instead of vector-of-vectors, 28-byte `Cand`), results bit-identical. Peak of a 486k-AND tile: **1.11 GB** (was 1.58 GB).

## Task 2 - ILM, power-aware PPA, global closure
* ILM keeps input->first-FF cones, last-FF->output cones, feed-through cones and the boundary flops; the rest is dropped. Dropped sinks become lumped load (`net_extra`), kept cells fed by
  dropped logic get pseudo-inputs with the full-tile arrival/slew, kept nets read by dropped logic get pseudo-outputs with the full-tile RAT; leakage / dynamic power / area of the dropped part are lumped.
  Shell power + lump == full-tile power to 1e-15 (tested). Rise/fall are folded to the pessimistic edge, so the ILM STA is **never more optimistic** than the flat STA
  (K=1 Mode A: within a few ps).
* **Reduction depends on the design.** Pipelined irregular tiles: 99.8 %. Pipelined MAC16 with 4 rows/stage: 72 %. A purely combinational tile has no reg-to-reg logic and keeps ~100 %.
  The "90-95 %" in the brief is not a property of the algorithm. The harness reports the measured number.
* Global STA walks instances in topological order running each instance's shell with the real arrival/slew of its drivers (forward) and the RATs of its fanout (backward); only one shell per
  unique module is live (LRU), the tables cost 20 B per top-level net. Mode A at 100M ANDs walked 10.7 M boundary cells in a few seconds.
* Boundary LR sizing: every unique module's shell is re-sized against the worst budget over all its instances; changed cells are written back (new ILM record + patch record) = the "dirty boundary tiles".
* Power: `P = 0.5*alpha*C*Vdd^2*f + leakage`; alpha from bit-parallel random simulation (input toggle probability `--act-beta`, registers settled). Mapper: area-flow DP becomes
  `area + w_power * (leak + sum_pins 0.5*alpha(leaf)*(cap+wire)*V^2*f)` (exact decomposition, off = old DP bit for bit). Sizer: normalised power term in the LR cost and a power-ordered recovery.
  Clock tree and internal power are **not modelled**. Measured on 6 random 6k-AND tiles at equal timing target: mapper term **-3.8 % power** on average (w_power=12), sizer term only
  -0.2 % more; one of six tiles misses the 8.0 ns target by 0.6 % with the strong setting. A power weight can never cost closure in the sizer (it retries power-unaware).
  Defaults: `w_power=12`, `sz_w_power=1`.

## Task 3 - hierarchical cut-point LEC
1. Every unique tile: golden AIG == mapped+sized netlist by the in-house SAT sweeper (matched registers). Verdict stored as a certificate keyed by
   `sha256(spec hash || impl hash || Liberty hash || tool tag)`, cached in memory and in the tile store -> identical triples are never proved twice.
2. Boundary miter over the cut points only (instance outputs are shared free variables of golden and implementation hierarchy); structurally equal wiring reduces to constant 0, any residual
   pair goes to the SAT engine for a counterexample. The implementation top level is re-read from the store (different net numbering than the golden one).
* A "certificate" is an attestation by this prover (verdict, stats, hashes, digest), **not** an independently checkable proof (no DRAT/LRAT). Soundness rests on the prover; it is tested with
  an injected wrong cell (`fault=1`), a swapped wire (`miswire=1`), an unproven module and a wrong module id - all rejected.
* Scope: wiring-only top level (no glue logic between modules); both hierarchies must instantiate the same module ids.

## Task 4 - AVX2 + AI tuner
* `native/simd.hpp`: `tt_and_pol` (4 cut truth tables / instruction), `npn_sig` (NPN-invariant signature, 4 / instruction, used as an **exact** pre-filter in front of the library hash lookup),
  `nldm_batch` (4 bilinear interpolations / iteration). Build with `make AVX2=1` / `AVX2=1 sh native/build.sh` / `EVOHDL_AVX2=1` (auto-build). `-ffp-contract=off` keeps results bit-identical to scalar:
  tested in C++ (selftest) and end to end (same cells / area / WNS / power from the scalar and AVX2 builds).
* **Measured speedup on the dev CPU: none** (60k-AND tile, best of 3: scalar 6.5-6.9 s, AVX2 7.1-7.4 s; mapper unchanged, the NLDM batch path was *slower* and is therefore opt-in via `-DEVO_SIMD_NLDM`).
  The micro-benchmark of `npn_sig` alone is 1.15x. Re-measure on your Ryzen before enabling it.
* `evohdl/ai_tuner.py`: numpy-only GP (Matern-5/2, marginal-likelihood length-scale) + expected improvement + Thompson sampling, preset bandit warm start, context (tile size, flop ratio, toggle, delay)
  so it learns across tiles. Knobs: target delay, cut_w_delay, w_power, sz_w_power, LR W / eta, delay_slack, max_cuts, pareto_k. Objectives PDP / EDP / PDAP with a missed-target penalty.
  On a synthetic objective it beats random search with equal budget in 7 of 8 seeds. `scale_100m.py --tune N` tunes on a 20k-AND proxy tile and applies the best knobs.

## Task 5 - harness and measured results (sandbox: 1 core, 4 GB, Ubuntu, g++ 13; sky130_hd_usable.lib)
| Run | AND nodes | Mapped cells | Area um^2 | WNS ns | Fmax MHz | Power mW | Peak RSS | Time | ILM | LEC |
|---|---|---|---|---|---|---|---|---|---|---|
| Mode A, 37,439 x pipelined MAC16, **full 100M** | 99,999,569 | 69,561,662 | 588,825,017 | +0.969 | 142.2 | 45,492 | **267 MB** | 8.1 s | 71.7 % | EQUIVALENT |
| Mode B, **1 of 200** real 500k tiles | 486,246 | 412,274 | 3,903,634 | +0.060 | 125.9 | 293.7 | **1114 MB** | 49.7 s | 99.8 % | EQUIVALENT |
Mode B for all 200 tiles was **not run** here: projected ~2.8 h on this one core (not measured). Per-tile peak is 1.11 GB, so with 500k tiles the governor allows one active tile; smaller
tiles allow `--jobs N` (4 x 100k-AND tiles: peak 1020 MB, tested). Power/timing numbers are model outputs (Liberty NLDM STA, ideal clock, no CTS / placement / wires beyond a per-pin constant).
Mode A used 37,439 instances (100M / measured tile size), not 47,820.
Peak RSS is the whole-process high-water mark (interpreter + Liberty tables included; per-stage resets are folded into a running maximum).

## Commands
```
sh native/selftest.sh                       # + AVX2=1 sh native/selftest.sh
python3 -m pytest tests/unit/test_v12_scale100m.py
python3 scripts/scale_100m.py --mode a                                  # 100M, ~10 s
python3 scripts/scale_100m.py --mode b --gates 2000000 --period 8       # 4 x 500k tiles, ~4 min on one core
python3 scripts/scale_100m.py --mode b --jobs 1 --profile fast          # full 200 tiles, effort 0: hours, one active tile
python3 scripts/scale_100m.py --mode both --tune 10 --objective edp
```
Profiles: `fast` (no resynthesis, 4 sizing iterations), `balanced` (default), `quality`.
