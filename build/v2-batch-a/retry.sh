#!/bin/bash
set -uo pipefail
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 MKL_NUM_THREADS=2
log=build/v2-batch-a
py=/home/acer_kings/miniforge3/envs/evohdl-eda/bin/python
while [[ ! -f "$log/benchmark-status.log" || $(wc -l < "$log/benchmark-status.log") -lt 24 ]]; do sleep 5; done
/usr/bin/time -v -o "$log/power-unit-final.time" "$py" -m pytest -q tests/unit/test_v2_power_opt.py > "$log/power-unit-final.log" 2>&1
bash "$log/scale-linux.sh"
sta="bash $(pwd)/benchmarks/competitive_suite/cached_tools/sta"
work="$log/picorv32/batch-a"
/usr/bin/time -v -o "$work/peak.time" timeout 450 "$py" benchmarks/run_v2_batch_a.py picorv32 batch-a --work "$work" --sta "$sta" > "$work/run.log" 2>&1
printf 'picorv32 batch-a retry %s\n' "$?" >> "$log/benchmark-status.log"
while read -r design arm code; do
  if [[ "$code" == 0 || ( "$design" == picorv32 && "$arm" == batch-a ) ]]; then continue; fi
  work="$log/$design/$arm"
  /usr/bin/time -v -o "$work/peak.time" timeout 450 "$py" benchmarks/run_v2_batch_a.py "$design" "$arm" --work "$work" --sta "$sta" > "$work/run.log" 2>&1
  printf '%s %s retry %s\n' "$design" "$arm" "$?" >> "$log/retry-status.log"
done < <(head -n 24 "$log/benchmark-status.log")
"$py" "$log/render.py"
/usr/bin/time -v -o "$log/power-unit-native0.time" env EVOHDL_NATIVE=0 "$py" -m pytest -q tests/unit/test_v2_power_opt.py > "$log/power-unit-native0.log" 2>&1
"$py" "$log/render.py"
/usr/bin/time -v -o "$log/power-unit-final.time" "$py" -m pytest -q tests/unit/test_v2_power_opt.py > "$log/power-unit-final.log" 2>&1
"$py" "$log/render.py"
work="$log/picorv32/batch-a"
/usr/bin/time -v -o "$work/peak.time" timeout 450 "$py" benchmarks/run_v2_batch_a.py picorv32 batch-a --work "$work" --sta "$sta" > "$work/run.log" 2>&1
printf 'picorv32 batch-a final %s\n' "$?" >> "$log/retry-status.log"
"$py" "$log/render.py"
work="$log/picorv32/v1"
/usr/bin/time -v -o "$work/peak.time" timeout 450 "$py" benchmarks/run_v2_batch_a.py picorv32 v1 --work "$work" --sta "$sta" > "$work/run.log" 2>&1
printf 'picorv32 v1 fresh %s\n' "$?" >> "$log/retry-status.log"
"$py" "$log/render.py"
