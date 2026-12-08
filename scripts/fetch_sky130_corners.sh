#!/usr/bin/env bash
# Build usable ff/ss/tt Liberty files (same 310-cell set as libs/sky130_hd_usable.lib) from the OpenSTA test data (official sky130_fd_sc_hd corners).
set -euo pipefail
cd "$(dirname "$0")/.."
T=$(mktemp -d)
git clone -q --depth 1 --filter=blob:none --sparse https://github.com/The-OpenROAD-Project/OpenSTA "$T/sta"
(cd "$T/sta" && git sparse-checkout set test/sky130hd)
mkdir -p libs/corners
for c in ff_n40C_1v95 ss_n40C_1v40; do
  python3 scripts/make_usable_lib.py "$T/sta/test/sky130hd/sky130_fd_sc_hd__$c.lib" "libs/corners/sky130_hd_${c}_usable.lib" --like libs/sky130_hd_usable.lib
done
cp libs/sky130_hd_usable.lib libs/corners/sky130_hd_tt_025C_1v80_usable.lib
rm -rf "$T"; echo "done: libs/corners/"
