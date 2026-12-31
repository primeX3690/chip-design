#!/usr/bin/env bash
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 PYTHONPATH=.
work=build/v2-batch-e
py=~/venv/bin/python
ulimit -v 1920000
while kill -0 "$1" 2>/dev/null; do sleep 5; done
run() {
    local name=$1
    shift
    /usr/bin/time -v -o "$work/$name.time" "$@" > "$work/$name.log" 2>&1
    printf '%s %s\n' "$name" "$?" | tee -a "$work/checks.txt"
}
run build-placed make -C native -j2
for arm in evohdl abc; do
    run "pico-$arm-v2" "$py" benchmarks/run_v2_batch_e.py "$arm" --out "$work/pico-$arm-v2"
done
run e-final "$py" -m pytest -q tests/unit/test_v2_batch_e.py
run native-selftest bash native/selftest.sh
for core in spi_uart_can_peripherals aes256_sha3_engine; do
    run "$core-v3" "$py" -m evohdl.eda ip generate "$core" --out "$work/$core-v3"
done
