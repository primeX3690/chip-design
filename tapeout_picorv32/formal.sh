#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
arm=${1:-evohdl}
case "$arm" in evohdl|abc_liberty) ;; *) exit 2 ;; esac
test -s "netlist/picorv32_$arm.v"
mkdir -p .work
cat > ".work/rtl-equivalence-$arm.ys" <<EOF
read_verilog -sv rtl/picorv32.v
synth -flatten -noabc -top picorv32
setundef -zero
opt_clean
design -stash rtl
read_liberty -ignore_miss_func -ignore_miss_data_latch ../libs/sky130_fd_sc_hd__tt_025C_1v80.lib
read_verilog netlist/picorv32_$arm.v
hierarchy -check -top picorv32
proc
flatten
opt_clean
design -stash gates
design -copy-from rtl -as gold picorv32
design -copy-from gates -as gate picorv32
equiv_make gold gate equiv
hierarchy -top equiv
equiv_struct
equiv_simple -undef
equiv_induct -undef -seq 4
equiv_status -assert
EOF
timeout 180s yosys -Q -s ".work/rtl-equivalence-$arm.ys" > ".work/rtl-equivalence-$arm.log" 2>&1
