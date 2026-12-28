#!/bin/bash
set -uo pipefail
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 MKL_NUM_THREADS=2
log=build/v2-batch-b
py=/home/acer_kings/miniforge3/envs/evohdl-eda/bin/python
pdk=/home/acer_kings/.ciel/ciel/sky130/versions/8afc8346a57fe1ab7934ba5a6056ea8b43078e71
route=$(tr -d '\r' < "$log/abc-route-dir.txt")
while ! grep -q 'Exit status:' "$log/resume.time"; do sleep 10; done
cp "$route/48-openroad-irdropreport/openroad-irdropreport.log" "$log/abc/irdrop.log"
/usr/bin/time -v -o "$log/abc-post.time" "$py" -m evohdl.eda run --flow rtl2gds --bundle "$log/abc" --route-dir "$route" --pdk-root "$pdk" --container ghcr.io/librelane/librelane:3.0.17 --post-route --timeout 4500 > "$log/abc-post.log" 2>&1
status=$?
"$py" "$log/render.py"
exit "$status"
