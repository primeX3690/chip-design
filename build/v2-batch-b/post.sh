#!/bin/bash
set -uo pipefail
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 MKL_NUM_THREADS=2
log=build/v2-batch-b
py=/home/acer_kings/miniforge3/envs/evohdl-eda/bin/python
pdk=/home/acer_kings/.ciel/ciel/sky130/versions/8afc8346a57fe1ab7934ba5a6056ea8b43078e71
for arm in abc picorv32; do
  if [[ $arm == abc ]]; then
    route_file=abc-route-dir.txt
    task=abc-post
  else
    route_file=resume-dir.txt
    task=evo-post
  fi
  route=$(tr -d '\r' < "$log/$route_file")
  /usr/bin/time -v -o "$log/$task.time" "$py" -m evohdl.eda run --flow rtl2gds --bundle "$log/$arm" --route-dir "$route" --pdk-root "$pdk" --container ghcr.io/librelane/librelane:3.0.17 --post-route --timeout 4500 > "$log/$task.log" 2>&1
  "$py" "$log/render.py"
done
