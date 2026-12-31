#!/usr/bin/env bash
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 PYTHONPATH=.
work=build/v2-batch-e
py=~/venv/bin/python
while kill -0 "$1" 2>/dev/null; do sleep 5; done
run() {
    local name=$1
    shift
    /usr/bin/time -v -o "$work/$name.time" "$@" > "$work/$name.log" 2>&1
    printf '%s %s\n' "$name" "$?" | tee -a "$work/checks.txt"
}
run spi-uart-can-final "$py" -m evohdl.eda ip generate spi_uart_can_peripherals --out "$work/spi_uart_can_peripherals-final"
run aes-sha-final "$py" -m evohdl.eda ip generate aes256_sha3_engine --out "$work/aes256_sha3_engine-final"
run all-batches "$py" -m pytest -q tests/unit/test_v2_power_opt.py tests/unit/test_v2_batch_b.py tests/unit/test_v2_batch_c.py tests/unit/test_v2_batch_d.py tests/unit/test_v2_batch_e.py
storage=$(mktemp -d /tmp/evohdl-batch-e.XXXXXX)
run scale-10b "$py" scripts/scale_10b.py --gates 10000000000 --workers 2 --store "$storage/10b.evt" --json "$work/scale_10b.json"
run full-unit "$py" -m pytest -q tests/unit
