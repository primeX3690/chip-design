#!/usr/bin/env bash
set -e
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 PYTHONPATH=.
work=build/v2-batch-d
local_storage=$(mktemp -d /tmp/evohdl-batch-d.XXXXXX)
mkdir "$local_storage/workers"
/usr/bin/time -v -o "$work/10b-linux.time" ~/venv/bin/python scripts/scale_10b.py \
    --gates 10000000000 --workers 2 --store "$local_storage/hier.evt" \
    --worker-cache "$local_storage/workers" --json "$work/scale_10b.json" > "$work/10b-linux.log" 2>&1
