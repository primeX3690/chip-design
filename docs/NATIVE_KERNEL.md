# EvoHDL C++ kernel (`native/`)

The hot loops of the synthesis flow are implemented in C++17 (single shared library, no third-party dependencies) and loaded
from Python through `ctypes` (`evohdl/eda/native.py`). The Python implementations stay in the tree as the reference
implementation; `EVOHDL_NATIVE=0` forces them, and the library is rebuilt automatically with `g++` if the prebuilt `.so` does
not load on your machine (`sh native/build.sh` or `make -C native`).

**Language choice.** C++ (not Rust): the container has g++ but no Rust toolchain, the kernel is a single translation unit that
compiles in ~20 s, and `ctypes` (instead of pybind11/PyO3) means nothing but a compiler is needed. ctypes releases the GIL,
so native calls can also run on Python threads.

## What is native

| Component | File | Status vs the Python reference |
|---|---|---|
| AIG with structural hashing + O(1) rollback | `aig.hpp` | same canonical layout / literal encoding as `aig.py` |
| Cut enumeration, DAG-aware rewrite/refactor (ISOP + algebraic factoring + Shannon recipes) | `opt.hpp`, `tt.hpp` | AND counts identical to Python on the parity tests |
| Balance, resubstitution (windows to 8 leaves, 0/1/2-resub) | `opt.hpp` | resub identical; balance differs only in tie order |
| CDCL SAT solver (2-watched literals, VSIDS, restarts, phase saving) | `sat.hpp` | new |
| SAT sweeping / functional reduction (`fraig`) | `fraig.hpp` | new algorithm (simulation signatures + windowed SAT proofs); not the Python choice-network sweep |
| Combinational + matched-state equivalence checking (miter, sweeping, windowed escalation, counterexamples) | `fraig.hpp` (`cec`) | new; used by `cec.py` when available; counterexamples are re-simulated by the caller |
| Cut-based technology mapper (priority cuts K<=6, NPN-orbit matching, area-flow / arrival DP, real-refcount rounds, exact-area recovery) | `map.hpp` | **exact** area parity with the Python mapper on the same AIG (tested) |
| Netlist -> AIG, bit-parallel toggle simulation (power) | `netlist.hpp` | power numbers bit-identical to Python |
| Fiduccia-Mattheyses hypergraph bisection / k-way partitioning | `partition.hpp`, `evohdl/eda/partition.py` | new |

Not ported (still Python): the choice-network builder and the mapper's choice-class path (`choices.py`, used up to ~12k ANDs),
STA/sizing (`sta.py`, `sizing.py`), Liberty parsing, elaboration. They are no longer the bottleneck on the 50k+ benchmarks.

## Using it

```
python -m evohdl.eda ...            # unchanged CLI; the kernel is picked up automatically
EVOHDL_NATIVE=0 python -m evohdl.eda ...   # force the pure-Python reference
python scripts/scale_native.py lg_mul96 mul128      # 50k+ gate scale runs (benchmarks/large/, benchmarks/rtl/)
python scripts/native_h2h.py                        # C++ flow vs the recorded Yosys+ABC areas
python scripts/make_native_report.py                # -> docs/NATIVE_KERNEL_RESULTS.md
```

```python
from evohdl.eda.partition import partition_aig
r = partition_aig(aig, k=8)         # r.part[var] -> block, r.cut, r.initial_cut, r.sizes
```

## Flow changes that the speed made affordable
* iterative remap limit: 12 000 -> 400 000 ANDs when the kernel is present;
* remap runs up to 12 strict-win iterations (was 5) and then restarts from jittered-area mappings of the same structure
  ("chains": up to 24 for tiny designs, 3 for 20k ANDs, off above), keeping the best verified result; chains run on a fork pool
  when `jobs>1` and merge in chain order, so `jobs=1` and `jobs=N` give identical results (tested);
* mapper area-jitter search is enabled for designs up to 60k ANDs (was <=600).

## Limits / honest notes
* Measured on a 1-vCPU sandbox: **no multi-core speed-up has been measured**; determinism across `jobs` is tested, wall-clock
  scaling on 8/16 cores is not.
* The Yosys numbers in the comparison are the recorded ones from an earlier run on the identical library; they were not re-run here.
* STA is still the Python NLDM model with the flat / fanout wire model; it is not signoff and was not recalibrated here.
* The remap stage is chaotic (different but equivalent starting netlists end in different local optima); results of single
  designs can move by a few percent between versions - use the aggregate table, not one row.
* The partitioner is single-level FM (no coarsening); cut sizes are for AIG hyperedges, not placed wirelength.
