from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd()))
from benchmarks.run_v2_batch_g import _netlist, _views
from evohdl.eda.liberty import load_liberty
from evohdl.eda.sta import Constraints, analyze, net_loads
from evohdl.eda.area_recovery import RecoveryTiming, _cell_models, _locked, _critical_splits

work = Path(__file__).resolve().parent / "sky130"
lib = load_liberty(work / "corner.lib")
cons = Constraints(period=50, clock_port="clk", default_load=0.01, wire_model="none")
for name in ("batch-g.v",):
    nl = _netlist(work / name, lib)
    timing, _ = _views(nl, lib)
    sta = analyze(timing, lib, cons)
    print(name, nl.area(lib), sta.min_period, 1000 / sta.min_period, flush=True)
    for step in sta.critical_path:
        print(vars(step), flush=True)
    rt = RecoveryTiming(nl, timing, lib, cons)
    rt.check(critical=True)
    _, usable = _cell_models(lib, rt.flat, nl)
    locked, frozen = _locked(nl, rt.flat, lib, usable)
    lock = dict(zip((c.name for c in rt.flat.comb), locked))
    slack = dict(zip((c.name for c in rt.flat.comb), rt.setup_slack))
    loads = net_loads(nl, lib, cons)
    fans = nl.fanouts(lib)
    for step in sta.critical_path[:3]:
        edges = fans[step.net]
        print(step.net, loads[step.net], len(edges), 'lock', lock.get(step.inst),
              'frozen', frozen[rt.flat.ids[step.net]], 'violation', rt.electrical.get(step.net), flush=True)
        for cell, pin in edges[:10]:
            print(cell.name, cell.type, cell.attributes, pin, slack.get(cell.name), flush=True)
    print('split choices', [(net, len(pins)) for net, pins, _ in _critical_splits(nl, timing, rt, lib)][:12], flush=True)
