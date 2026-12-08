#!/usr/bin/env bash
# Download the open SkyWater sky130_fd_sc_hd Liberty file (Apache-2.0) for REAL area/timing numbers.
# Needs internet access (not available in the Claude sandbox). Run from the repo root.
set -euo pipefail
mkdir -p libs
URL="https://raw.githubusercontent.com/google/skywater-pdk-libs-sky130_fd_sc_hd/main/timing/sky130_fd_sc_hd__tt_025C_1v80.lib"
curl -fL "$URL" -o libs/sky130_fd_sc_hd__tt_025C_1v80.lib
echo "saved libs/sky130_fd_sc_hd__tt_025C_1v80.lib"
echo "Then:  python -m evohdl.pd designs/seed/prime_alu32.v --lib libs/sky130_fd_sc_hd__tt_025C_1v80.lib --tech config/tech_sky130.json"
echo "Note: the pure-Python Liberty parser is slow on this ~10 MB file; see --native-lib-max-mb in 'evohdl.eda compare'."
