#!/bin/bash
set -euo pipefail
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 MKL_NUM_THREADS=2
log=build/v2-batch-b
py=/home/acer_kings/miniforge3/envs/evohdl-eda/bin/python
pdk=/home/acer_kings/.ciel/ciel/sky130/versions/8afc8346a57fe1ab7934ba5a6056ea8b43078e71
/usr/bin/time -v -o "$log/build.time" make -C native -j2 > "$log/build.log" 2>&1
/usr/bin/time -v -o "$log/focused.time" "$py" -m pytest -q tests/unit/test_v2_batch_b.py tests/unit/test_v2_power_opt.py > "$log/focused.log" 2>&1
/usr/bin/time -v -o "$log/prepare.time" "$py" benchmarks/run_v2_batch_b.py --batch-a build/v2-batch-a/picorv32/batch-a --out "$log/picorv32" > "$log/prepare.log" 2>&1
route=$(mktemp -d /var/tmp/evohdl-v2-route.XXXXXX)
printf '%s\n' "$route" > "$log/route-dir.txt"
df -m "$route" > "$log/free-disk.log"
/usr/bin/time -v -o "$log/route.time" "$py" -m evohdl.eda run --flow rtl2gds --bundle "$log/picorv32" --pdk-root "$pdk" --container ghcr.io/librelane/librelane:3.0.17 --route-dir "$route" > "$log/route.log" 2>&1
