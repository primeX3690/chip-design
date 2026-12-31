#!/usr/bin/env bash
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 PYTHONPATH=.
work=build/v2-batch-d
py=~/venv/bin/python
run() {
    local name=$1
    shift
    /usr/bin/time -v -o "$work/$name.time" "$@" > "$work/$name.log" 2>&1
    local rc=$?
    printf '%s %s\n' "$name" "$rc" | tee -a "$work/checks.txt"
}
run selftest bash native/selftest.sh
for arm in 300k 4k 4k-timing 77k yosys; do
    run "$arm" "$py" benchmarks/run_v2_batch_d.py "$arm" --out "$work/$arm"
done
run abc-regression "$py" -m pytest -q tests/unit/test_v2_power_opt.py tests/unit/test_v2_batch_b.py tests/unit/test_v2_batch_c.py
run unit "$py" -m pytest -q tests/unit
run 10b "$py" scripts/scale_10b.py --gates 10000000000 --workers 2 --json "$work/scale_10b.json"
