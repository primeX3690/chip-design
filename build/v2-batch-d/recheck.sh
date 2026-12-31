#!/usr/bin/env bash
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 PYTHONPATH=.
work=build/v2-batch-d
py=~/venv/bin/python
while kill -0 "$1" 2>/dev/null; do sleep 5; done
run() {
    local name=$1
    shift
    /usr/bin/time -v -o "$work/$name.time" "$@" > "$work/$name.log" 2>&1
    local rc=$?
    printf '%s %s\n' "$name" "$rc" | tee -a "$work/rechecks.txt"
}
run yosys-fixed "$py" benchmarks/run_v2_batch_d.py yosys --out "$work/yosys-fixed"
run final-focused "$py" -m pytest -q tests/unit/test_v2_batch_d.py tests/unit/test_v2_power_opt.py tests/unit/test_v2_batch_b.py tests/unit/test_v2_batch_c.py
