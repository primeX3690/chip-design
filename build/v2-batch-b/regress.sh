#!/bin/bash
set -uo pipefail
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 MKL_NUM_THREADS=2
log=build/v2-batch-b
py=/home/acer_kings/miniforge3/envs/evohdl-eda/bin/python
pdk=/home/acer_kings/.ciel/ciel/sky130/versions/8afc8346a57fe1ab7934ba5a6056ea8b43078e71
while ! grep -q 'Exit status:' "$log/route.time" 2>/dev/null; do sleep 5; done
/usr/bin/time -v -o "$log/selftest.time" bash native/selftest.sh > "$log/selftest.log" 2>&1
/usr/bin/time -v -o "$log/epfl.time" "$py" benchmarks/run_v2_batch_b.py --epfl --out "$log/epfl" > "$log/epfl.log" 2>&1
store=$(mktemp -d /var/tmp/evohdl-v2-scale.XXXXXX)
/usr/bin/time -v -o "$log/scale.time" "$py" scripts/scale_10b.py --gates 10000000000 --workers 1 --timeout 900 --json "$log/scale.json" --store "$store/hier.evt" > "$log/scale.log" 2>&1
/usr/bin/time -v -o "$log/full-unit.time" "$py" -m pytest -q tests/unit > "$log/full-unit.log" 2>&1
/usr/bin/time -v -o "$log/fallback.time" env EVOHDL_NATIVE=0 "$py" -m pytest -q tests/unit/test_v2_batch_b.py tests/unit/test_v2_power_opt.py > "$log/fallback.log" 2>&1
bash "$log/route.sh"
/usr/bin/time -v -o "$log/abc-prepare.time" "$py" benchmarks/run_v2_batch_b.py --baseline --batch-a build/v2-batch-a/picorv32/yosys --out "$log/abc" > "$log/abc-prepare.log" 2>&1
if [[ -f "$log/abc/handoff.json" ]]; then
  pdk=/home/acer_kings/.ciel/ciel/sky130/versions/8afc8346a57fe1ab7934ba5a6056ea8b43078e71
  route=$(mktemp -d /var/tmp/evohdl-v2-abc.XXXXXX)
  printf '%s\n' "$route" > "$log/abc-route-dir.txt"
  /usr/bin/time -v -o "$log/abc-route.time" "$py" -m evohdl.eda run --flow rtl2gds --bundle "$log/abc" --pdk-root "$pdk" --container ghcr.io/librelane/librelane:3.0.17 --route-dir "$route" > "$log/abc-route.log" 2>&1
fi
"$py" "$log/render.py"
"$py" "$log/render.py"
/usr/bin/time -v -o "$log/focused.time" "$py" -m pytest -q tests/unit/test_v2_batch_b.py tests/unit/test_v2_power_opt.py > "$log/focused.log" 2>&1
"$py" "$log/render.py"
