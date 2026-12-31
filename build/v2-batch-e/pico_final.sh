#!/usr/bin/env bash
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 PYTHONPATH=.
work=build/v2-batch-e
py=~/venv/bin/python
run() {
    local name=$1
    shift
    /usr/bin/time -v -o "$work/$name.time" "$@" > "$work/$name.log" 2>&1
    local rc=$?
    printf '%s %s\n' "$name" "$rc" | tee -a "$work/checks.txt"
    return "$rc"
}
evo=/var/tmp/evohdl-v2-resume.ruhyBe/final
abc=/var/tmp/evohdl-v2-abc.3mWJ8g
run pico-placed-final "$py" benchmarks/run_v2_batch_e.py evohdl --out "$work/pico-placed-final" \
    --netlist "$evo/nl/picorv32.nl.v" --def "$evo/def/picorv32.def" --spef "$evo/spef/nom/picorv32.nom.spef"
run abc-placed-final "$py" benchmarks/run_v2_batch_e.py abc --out "$work/abc-placed-final" \
    --netlist "$abc/44-openroad-fillinsertion/picorv32.nl.v" --def "$abc/44-openroad-fillinsertion/picorv32.def" \
    --spef "$abc/46-openroad-rcx/nom/picorv32.nom.spef"
run pico-cli "$py" -m evohdl.eda sta "$evo/nl/picorv32.nl.v" --mapped --top picorv32 \
    --lib libs/sky130_fd_sc_hd__tt_025C_1v80.lib --sdc build/v2-batch-b/picorv32/constraints.sdc \
    --def "$evo/def/picorv32.def" --spef "$evo/spef/nom/picorv32.nom.spef" \
    --multiphysics-signoff --out "$work/pico-cli.json"
