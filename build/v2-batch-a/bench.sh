#!/bin/bash
set -uo pipefail
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 MKL_NUM_THREADS=2
log=build/v2-batch-a
py=/home/acer_kings/miniforge3/envs/evohdl-eda/bin/python
sta="bash $(pwd)/benchmarks/competitive_suite/cached_tools/sta"
/usr/bin/time -v -o "$log/build-final.time" make -C native -j2 > "$log/build-final.log" 2>&1 || exit $?
/usr/bin/time -v -o "$log/power-unit-final.time" "$py" -m pytest -q tests/unit/test_v2_power_opt.py > "$log/power-unit-final.log" 2>&1 || exit $?
for design in picorv32 adder cavlc ctrl dec int2float priority router; do
  for arm in batch-a v1 yosys; do
    work="$log/$design/$arm"
    mkdir -p "$work"
    /usr/bin/time -v -o "$work/peak.time" timeout 450 "$py" benchmarks/run_v2_batch_a.py "$design" "$arm" --work "$work" --sta "$sta" > "$work/run.log" 2>&1
    printf '%s %s %s\n' "$design" "$arm" "$?" >> "$log/benchmark-status.log"
  done
done
