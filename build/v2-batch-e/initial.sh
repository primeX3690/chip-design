#!/usr/bin/env bash
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 PYTHONPATH=.
work=build/v2-batch-e
py=~/venv/bin/python
run() {
    local name=$1
    shift
    /usr/bin/time -v -o "$work/$name.time" "$@" > "$work/$name.log" 2>&1
    printf '%s %s\n' "$name" "$?" | tee -a "$work/checks.txt"
}
run build make -C native -j2
for core in space_watchdog_tmr axi4_lite_interconnect spi_uart_can_peripherals aes256_sha3_engine; do
    run "$core" "$py" -m evohdl.eda ip generate "$core" --out "$work/$core"
done
