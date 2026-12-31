from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path.cwd()))
from benchmarks.run_industry_ppa import CONE, read_blif
from benchmarks.run_v2_batch_g import _measure, _netlist, _views
from evohdl.eda.area_recovery import RecoveryTiming, _logic_edits
from evohdl.eda.liberty import load_liberty
from evohdl.eda.opt import balance, optimize, share_mux_decoders
from evohdl.eda.sta import Constraints
from evohdl.eda.techmap import techmap

root = Path(__file__).resolve().parent
original = root / "asap7-shared-mux"
work = root / "asap7-mapping-choices"
work.mkdir(exist_ok=True)
corner = original / "corner.lib"
wrapper = original / "pico/wrapper.json"
lib = load_liberty(corner)
cons = Constraints(period=5, clock_port="clk", default_load=0.01, wire_model="none")

def power_choice(physical):
    timing, functional = _views(physical, lib)
    raw = _measure(physical, lib, timing, functional, cons)
    rt = RecoveryTiming(physical, timing, lib, cons)
    _, baseline = rt.check()
    for _ in range(3):
        candidate, view, (swaps, _) = _logic_edits(physical, timing, rt, lib, "switching")
        if not swaps:
            break
        trial = RecoveryTiming(candidate, view, lib, cons)
        ok, report = trial.check(rt.electrical)
        if not ok or report[1] > baseline[1] + 1e-12:
            break
        physical, timing, rt = candidate, view, trial
        print('switches', swaps, flush=True)
    _, functional = _views(physical, lib)
    return raw, _measure(physical, lib, timing, functional, cons)

print('repeated power recovery', power_choice(_netlist(root / "asap7-power-rerun/batch-g.v", lib)), flush=True)
decoded = share_mux_decoders(read_blif((original / "pico/cone.blif").read_text(encoding="utf-8")))
for rounds, balance_after in ((1, False), (3, False), (4, False), (2, True), (3, True)):
    aig = optimize(decoded, effort=2, rounds=rounds)
    if balance_after:
        aig = balance(aig)
    mapped = techmap(aig, lib, "area", CONE)
    name = f"rounds-{rounds}-balance-{int(balance_after)}"
    cone = work / f"{name}.v"
    cone.write_text(mapped.to_verilog(lib), encoding="utf-8")
    result = work / f"{name}-full.v"
    commands = f'read_liberty -lib -ignore_miss_func "{corner}"; read_json "{wrapper}"; read_verilog "{cone}"; hierarchy -check -top picorv32; flatten; clean -purge; check -assert; write_verilog -noattr -noexpr -norename "{result}"'
    subprocess.run(["yosys", "-Q", "-q", "-p", commands], check=True)
    print(name, aig.num_ands(), power_choice(_netlist(result, lib)), flush=True)
