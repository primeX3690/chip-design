#!/usr/bin/env bash
export EVOHDL_MAX_THREADS=2 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 PYTHONPATH=.
work=build/v2-batch-e
py=~/venv/bin/python
while kill -0 "$1" 2>/dev/null; do sleep 5; done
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
run pico-v2-full "$py" benchmarks/run_v2_batch_e.py evohdl --out "$work/pico-v2-full" \
    --netlist "$evo/nl/picorv32.nl.v" --def "$evo/def/picorv32.def" --spef "$evo/spef/nom/picorv32.nom.spef"
run pico-v2-baseline "$py" benchmarks/run_v2_batch_e.py abc --out "$work/pico-v2-baseline" \
    --netlist "$abc/44-openroad-fillinsertion/picorv32.nl.v" --def "$abc/44-openroad-fillinsertion/picorv32.def" \
    --spef "$abc/46-openroad-rcx/nom/picorv32.nom.spef"
for core in space_watchdog_tmr axi4_lite_interconnect; do
    run "$core-final" "$py" -m evohdl.eda ip generate "$core" --out "$work/$core-final"
done
