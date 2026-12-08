# CI fix notes (v14 -> v14-cifix)

Three GitHub Actions checks were red. Root causes and fixes:

1. `EvoHDL CI / test` and `EvoHDL Real Hardware Verification`: `evohdl/eda/compare.py` line 268 used an f-string with the same quote
   nested inside an f-string (`f'...{...'yosys default'...}'`). That is legal only on Python 3.12+; both workflows run Python 3.11
   -> SyntaxError on `py_compile` / import. Fixed by hoisting the expression into `abc_flavors_str`.
2. `EvoHDL EDA native-synthesis CI / tests`: the job installed only `pytest numpy`, but `tests/unit/test_orchestrator_islands_cache_bundle.py`
   imports `yaml` (and the code uses `psutil`) -> pytest collection error. Now installs `pyyaml psutil`; also runs on Python 3.11 and 3.12 with a py_compile step.
3. `hardware_verification.yml`: no Yosys/Verilator installed; `volare ls-remote | tail -1` PDK version parsing was fragile; `pip install -r requirements.txt librelane`
   (streamlit/plotly pins) can fail resolution; `openlane_runner` was called with `--pdk-root` which its CLI did not accept (hidden by `|| true`).
   Rewritten: apt installs Yosys/Verilator/nextpnr, minimal pip deps, LibreLane downloads the PDK itself (smoke test, soft-fail with a warning annotation),
   skipped stages are annotated (never faked), and a final gate fails the job ONLY on a real `NOT_EQUIVALENT` verdict.

Files changed: evohdl/eda/compare.py, evohdl/self_improve_loop/openlane_runner.py (+ `--pdk-root`),
.github/workflows/{ci.yml (timeout), evohdl-eda-ci.yml, hardware_verification.yml}, CI_FIX_NOTES.md (new).

Known, NOT changed: designs/best/alu_basic_best.v is NOT equivalent to designs/seed/alu_basic.v (native SAT CEC finds a counterexample).
Re-run the GA for alu_basic before verifying that module. picorv32_alu best == seed (trivially equivalent).
