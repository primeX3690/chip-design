from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path.cwd()))
from benchmarks.run_v2_batch_g import PERIODS, _measure, _netlist, _views
from evohdl.eda.area_recovery import RecoveryTiming
from evohdl.eda.liberty import load_liberty
from evohdl.eda.sta import Constraints

root = Path(__file__).resolve().parent
work = root / "mapping-trial"
for pdk in sys.argv[1:]:
    original = root / pdk
    corner = original / "corner.lib"
    lib = load_liberty(corner)
    cons = Constraints(period=PERIODS[pdk], clock_port="clk", default_load=0.01, wire_model="none")
    baseline = _netlist(original / "pico/evohdl.v", lib)
    t, f = _views(baseline, lib)
    rt = RecoveryTiming(baseline, t, lib, cons)
    _, metrics = rt.check()
    print(pdk, 'original', _measure(baseline, lib, t, f, cons), metrics.tolist(), flush=True)
    for tag in ("decoded", "optimized"):
        cone = work / f"{pdk}-{tag}.v"
        if not cone.exists():
            continue
        result = work / f"{pdk}-{tag}-full.v"
        wrapper = original / "pico/wrapper.json"
        command = f'read_liberty -lib -ignore_miss_func "{corner}"; read_json "{wrapper}"; read_verilog "{cone}"; hierarchy -check -top picorv32; flatten; clean -purge; check -assert; write_verilog -noattr -noexpr -norename "{result}"'
        subprocess.run(["yosys", "-Q", "-q", "-p", command], check=True)
        physical = _netlist(result, lib)
        t, f = _views(physical, lib)
        trial = RecoveryTiming(physical, t, lib, cons)
        safe, metrics = trial.check(rt.electrical)
        print(pdk, tag, _measure(physical, lib, t, f, cons), metrics.tolist(), safe, flush=True)
