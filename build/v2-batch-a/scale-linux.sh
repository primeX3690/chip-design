#!/bin/bash
set -euo pipefail
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 MKL_NUM_THREADS=2
log=build/v2-batch-a
py=/home/acer_kings/miniforge3/envs/evohdl-eda/bin/python
store=$(mktemp -d /tmp/evohdl-v2-scale.XXXXXX)
/usr/bin/time -v -o "$log/scale-linux.time" "$py" scripts/scale_10b.py --gates 10000000000 --workers 1 --timeout 900 --json "$log/scale-linux.json" --store "$store/hier.evt" > "$log/scale-linux.log" 2>&1
