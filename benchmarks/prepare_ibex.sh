#!/usr/bin/env bash
# Lower the default upstream Ibex top with Yosys Slang and export its combinational partition.
set -euo pipefail

if [[ $# != 2 ]]; then
  echo "usage: bash benchmarks/prepare_ibex.sh IBEX_CHECKOUT OUTPUT_DIR" >&2
  exit 2
fi

src=$(realpath "$1")
mkdir -p "$2"
out=$(realpath "$2")
work=$(mktemp -d)
trap 'rm -r -- "$work"' EXIT
git -C "$src" archive HEAD rtl vendor/lowrisc_ip | tar -x -C "$work"
cd "$work"

# This unused declaration is a lint sink. A net assignment avoids Slang trying to
# evaluate runtime signals as an initial register value. The checkout is untouched.
sed -i 's/logic unused_scramble_inputs =/wire unused_scramble_inputs =/' rtl/ibex_top.sv
prim=vendor/lowrisc_ip/ip/prim/rtl
generic=vendor/lowrisc_ip/ip/prim_generic/rtl
dv=vendor/lowrisc_ip/dv/sv/dv_utils
sources=("$prim"/prim_{util,mubi,secded}_pkg.sv "$generic"/prim_{ram_1p_pkg,pkg}.sv
         "$generic"/prim_{clock_gating,buf,flop,and2,clock_mux2}.sv "$prim"/prim_onehot_*.sv rtl/*.sv)

cat > prepare.ys <<EOF
read_slang --top ibex_top -D SYNTHESIS -I$prim -I$dv -Irtl ${sources[*]}
hierarchy -check -top ibex_top
synth -flatten -noabc -top ibex_top
abc -g AND
opt_clean
splitnets -ports
submod -name evohdl_comb t:\$_AND_ t:\$_NOT_
check -assert
select ibex_top
write_verilog -noattr -norename -selected ibex_state_wrapper.v
select -clear
hierarchy -check -top evohdl_comb
check -assert
write_blif ibex_comb.blif
EOF

yosys -Q -T -s prepare.ys >"$out/prepare.log" 2>&1
cp ibex_comb.blif ibex_state_wrapper.v "$out/"
git -C "$src" rev-parse HEAD >"$out/source-revision.txt"
