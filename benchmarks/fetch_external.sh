#!/bin/sh
# Clone public benchmark sources into benchmarks/external/ (git-ignored). Needs network. Commit hashes are recorded.
set -e
cd "$(dirname "$0")" && mkdir -p external && cd external
: > SOURCES.txt
for u in https://github.com/lsils/benchmarks https://github.com/YosysHQ/picorv32 https://github.com/lowRISC/ibex; do
  d=$(basename "$u"); [ -d "$d" ] || git clone --depth 1 "$u" "$d"
  echo "$d $(git -C "$d" rev-parse HEAD)" | tee -a SOURCES.txt
done
echo 'EPFL:     python benchmarks/run_real_benchmarks.py --epfl-dir benchmarks/external/benchmarks --epfl-format blif'
echo 'PicoRV32: python benchmarks/run_real_benchmarks.py --only picorv32 --yosys-frontend --design picorv32=picorv32:benchmarks/external/picorv32/picorv32.v'
echo 'Ibex:     bash benchmarks/prepare_ibex.sh benchmarks/external/ibex benchmarks/external/ibex-build'
echo '          python benchmarks/run_real_benchmarks.py --only ibex_comb --design ibex_comb=evohdl_comb:benchmarks/external/ibex-build/ibex_comb.blif'
