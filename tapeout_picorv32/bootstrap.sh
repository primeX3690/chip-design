#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p rtl .work/native netlist
cp ../native/*.{cpp,hpp,sh} .work/native/
sh .work/native/build.sh | tee .work/native-build.log
revision=ef203c2b0a3fb793280f5114941416c425c5b461
if [ ! -s rtl/picorv32.v ]; then
    curl -fsSL --retry 3 "https://raw.githubusercontent.com/YosysHQ/picorv32/$revision/picorv32.v" -o rtl/picorv32.v.part
    mv rtl/picorv32.v.part rtl/picorv32.v
fi
sha256sum rtl/picorv32.v ../libs/sky130_fd_sc_hd__tt_025C_1v80.lib ../libs/sky130_hd_usable.lib
