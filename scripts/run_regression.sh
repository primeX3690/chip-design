#!/usr/bin/env sh
# Full v14 regression: RL report run, C++ selftest (scalar + AVX2), all unit tests (native kernel), all unit tests with EVOHDL_NATIVE=0.
# Uses real pytest when installed, else the offline stand-in scripts/sandbox_mini_pytest.py.  Writes build/bench/reg_*.txt
cd "$(dirname "$0")/.."
mkdir -p build/bench
if python3 -c "import pytest" 2>/dev/null; then RUN="python3 -m pytest -q tests"; else RUN="python3 scripts/sandbox_mini_pytest.py tests"; fi
python3 scripts/rl_report_run.py --episodes 6 > build/bench/reg_rl.txt 2>&1
AVX2=0 sh native/selftest.sh 2000000 > build/bench/reg_selftest_scalar.txt 2>&1
AVX2=1 sh native/selftest.sh 2000000 > build/bench/reg_selftest_avx2.txt 2>&1
$RUN > build/bench/reg_unit_native.txt 2>&1
EVOHDL_NATIVE=0 $RUN > build/bench/reg_unit_native0.txt 2>&1
echo done > build/bench/reg_done.txt
