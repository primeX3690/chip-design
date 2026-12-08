# What is and is not measured (honest status)

| Claim | Status |
|---|---|
| Mutants are checked for functional correctness (Verilator, 300-950 vectors) | Implemented; needs Verilator to run |
| Generic Yosys cell count / logic depth as the GA fitness proxy | Implemented; needs Yosys to run |
| GA finds smaller/faster RTL than the human-written seed | **Not demonstrated.** The only recorded gain (alu_basic ~3%) was reward hacking: it broke `zero_flag`, which the old testbench never checked; Yosys formal proves NOT_EQUIVALENT. Fixed in v6 (testbench + guard). picorv32_alu: 0.0% |
| Real sky130 die area (OpenLane) | **Never run.** Needs Docker or the `hardware_verification` GitHub workflow |
| Real sky130 timing (OpenSTA) | **Never run** |
| FPGA place-and-route (nextpnr-ice40) | Run once: 15.45 ns routed critical path, 648/7680 LUTs on picorv32_alu |
| Per-generation formal equivalence (hybrid/formal mode), eval cache, island model | **Implemented 2026-10, unit-tested with mocked tools; no speedup or improvement measured yet** |
| Yosys pass-pipeline / `abc -g` mutations | **Implemented 2026-10; recipes not yet validated against a real Yosys** (an invalid pass for your Yosys version is a safe no-op) |
| AST parser + 10 syntax-tree operators | **Implemented and verified offline**: round-trip on all seeds; each operator differentially simulated (pure Python) original-vs-mutant on random stimulus; chained mutations stay equivalent. Real-tool acceptance rates unknown |
| fsm_seqdet / mult_seq8 seeds + testbenches | Seeds match independent golden models in pure-Python simulation (3000-4000 cycles); generated C++ testbenches compile (g++ -Wall) and pass against C++ stand-ins. **Not run through Verilator or the GA** |
| Automated formal pipeline (SAT / equiv_make / eqy / BMC) | **Implemented; orchestration unit-tested with mocked tools.** The Yosys/eqy scripts themselves are unverified until `python -m evohdl.sandbox.formal_pipeline --selftest` is run |
| Native EDA kernel (elaborate / optimize / CEC / map / STA / power) | **Implemented and tested offline (172 unit tests, all pure Python).** Elaborator fuzzed against pysim; every optimizer pass and every mapped netlist proven equivalent by the in-house CEC on the benchmark set (mult6: simulation only). Library is fictional; no physical design |
| Benchmark baseline (`benchmarks/eda_regression.db`) | 17 circuits recorded with this flow version; `python -m evohdl.eda regress` exits 1 on regressions |
| Head-to-head vs Yosys+ABC (`evohdl.eda compare`) + verified pre-pass | **Harness implemented and unit-tested with a mocked Yosys (180 tests); pre-pass output proven equivalent on all 13 native-supported combinational benchmarks by in-house CEC and Verilog round trip. NO real Yosys result exists yet, so no claim of improvement is made.** The shipped baseline numbers use a fictional library |
| FPGA demo / silicon | Script (`scripts/fpga_ice40_demo.sh`) written, **never run**; no board or chip measurement exists |
| Hierarchical / SystemVerilog seeds | **Implemented 2026-10 for the Yosys built-in SV subset; only exercised with mocks** (`--selftest` exercises the real scripts) |
| Formal equivalence seed vs best | Implemented (Yosys miter + SAT); only runs in the post-run hardware pipeline, not per generation; bounded for sequential designs |

To produce real numbers: see README "Real Hardware Verification Flow". Re-run the GA, then
`python run_self_learner.py --config config/config_picorv32_alu.yaml --full-verify`.

## 2026-10-30 update: real sky130 head-to-head
See `benchmarks/reports/H2H_SKY130.md`. Native synthesis: geomean 1.37x Yosys+ABC area (0 wins / 2 ties / 14 losses of 16). GA on `prime_alu32`: -3.97% generic cells, +0.28% real sky130 area (no gain); formal proof PROVEN_UNBOUNDED. Next engineering target: AIG rewriting/balancing + a mapper that uses 5-6 input cells and area recovery.

## 2026-10-30 (later): mapper v2
Native synthesis geomean vs Yosys+ABC on sky130: 1.368x -> 1.026x (3 wins / 6 ties / 7 losses of 16). Changes: 6-input-cut mapper with exact-area
recovery, DAG-aware (MFFC) rewriting + ISOP candidates, mux-tree bit-select, majority-form carries, column-compression multi-operand adds,
multi-start mapping. Not done: choice-based mapping (ABC `dch`) and resubstitution -- the remaining gap on ALU-type logic (`prime_alu32` +15%).

## 2026-10-31: choices, resub, sweeping CEC
Native geomean 1.023x Yosys+ABC on sky130 (16 benchmarks), all EQUIVALENT (proved). New: SAT-sweeping CEC (`evohdl/eda/cec.py: sweep_miter`),
structural-choice mapping (`evohdl/eda/choices.py`), resubstitution + resyn2-style script (`evohdl/eda/opt.py`), one-hot `case` lowering,
deterministic elaboration (hash-seed independent). `prime_alu32`: +15.1% -> +6.0%. Remaining gap = cross-operation sharing / global restructuring
(per-opcode native is smaller than Yosys; feeding Yosys' own AIG to the native mapper gives 5739 um^2 < Yosys 5887).

## 2026-11-11: final
Native geomean 0.989x Yosys+ABC (8 wins / 2 ties / 6 losses of 16), all EQUIVALENT. Runtime work only since v4 (same areas): total native time for the 16 went
163.7 s -> 59.9 s; mul16 108 s -> 22 s, mul32 212 s -> 51 s, mul64 245 s -> 192 s, mul128 1109 s -> 889 s. Measured on this release: mul128 (145,792 gates) completes and
is proved equivalent (547,268.6 um^2); Yosys baseline for it not obtained. Open: popcnt16 +5.6%, prime_alu32 +5.2%, cmp16 +4.3% (AIG-level restructuring, not the mapper:
feeding Yosys' own AIG to the native mapper beats Yosys on all three); detailed routing/DRC; timing comparison; >150k gates.

