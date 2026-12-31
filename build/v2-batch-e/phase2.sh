#!/usr/bin/env bash
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 PYTHONPATH=.
work=build/v2-batch-e
py=~/venv/bin/python
ulimit -v 1920000
run() {
    local name=$1
    shift
    /usr/bin/time -v -o "$work/$name.time" "$@" > "$work/$name.log" 2>&1
    printf '%s %s\n' "$name" "$?" | tee -a "$work/checks.txt"
}
run e-focused "$py" -m pytest -q tests/unit/test_v2_batch_e.py
for arm in evohdl abc; do
    run "pico-$arm" "$py" benchmarks/run_v2_batch_e.py "$arm" --out "$work/pico-$arm"
done
for core in axi4_lite_interconnect spi_uart_can_peripherals aes256_sha3_engine; do
    run "$core-v2" "$py" -m evohdl.eda ip generate "$core" --out "$work/$core-v2"
done
