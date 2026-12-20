#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export EVOHDL_NATIVE_LIB="$PWD/.work/native/evohdl_native.so"
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
if [[ ! -s $EVOHDL_NATIVE_LIB || ! -s rtl/picorv32.v ]]; then
    bash bootstrap.sh
fi
python_bin=${PYTHON:-python3}
for arm in evohdl abc_liberty; do
    output=netlist/picorv32_${arm}.v
    "$python_bin" synthesize.py --arm "$arm" --work ".work/$arm" --out "$output"
done
