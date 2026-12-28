#!/bin/bash
set -uo pipefail
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 MKL_NUM_THREADS=2
log=build/v2-batch-b
py=/home/acer_kings/miniforge3/envs/evohdl-eda/bin/python
pdk=/home/acer_kings/.ciel/ciel/sky130/versions/8afc8346a57fe1ab7934ba5a6056ea8b43078e71
old=/var/tmp/evohdl-v2-route.vLNAZO/36-openroad-detailedrouting
route=$(mktemp -d /var/tmp/evohdl-v2-resume.XXXXXX)
printf '%s\n' "$route" > "$log/resume-dir.txt"
cp "$log/picorv32/rtl2gds.json" "$log/initial-route.json"
/usr/bin/time -v -o "$log/resume.time" "$py" -m evohdl.eda run --flow rtl2gds --bundle "$log/picorv32" --pdk-root "$pdk" --container ghcr.io/librelane/librelane:3.0.17 --route-dir "$route" --drt-threads 1 --resume-state "$old/state_in.json" --router-checkpoint "$old/snapshots/drt_iter8.odb" > "$log/resume.log" 2>&1
"$py" "$log/render.py"
