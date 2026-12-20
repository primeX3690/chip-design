#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p .work/container_vendor
python_bin=${PYTHON:-python3}
"$python_bin" -m pip install --disable-pip-version-check --no-cache-dir --no-deps \
    --python-version 3.13 --target .work/container_vendor \
    'openlane==2.3.10' 'volare==0.20.6' 'yamlcore==0.0.2' 'ioplace-parser==0.4.0' \
    'antlr4-python3-runtime==4.9.3'
