from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd()))
from benchmarks.run_v2_batch_g import _netlist, _views
from evohdl.eda.liberty import load_liberty
from evohdl.eda.sta import Constraints, analyze, estimate_power
from evohdl.eda.cec import sequential_equiv_matched
from evohdl.eda.area_recovery import RecoveryTiming, _delay_buffers, _buffer_branches, _cell_models, _locked
from evohdl.eda.power_opt import _names

work = Path(__file__).resolve().parent / "sky130"
lib = load_liberty(work / "corner.lib")
nl = _netlist(work / "batch-g.v", lib)
timing, functional = _views(nl, lib)
cons = Constraints(period=50, clock_port="clk", default_load=0.01, wire_model="none")
rt = RecoveryTiming(nl, timing, lib, cons)
_, baseline = rt.check(critical=True)
_, usable = _cell_models(lib, rt.flat, nl)
locked, frozen = _locked(nl, rt.flat, lib, usable)
eligible = {c.name: s for c, s, flag in zip(rt.flat.comb, rt.setup_slack, locked) if not flag}
drivers = nl.drivers(lib)
raw = []
for net, edges in nl.fanouts(lib).items():
    if net not in rt.electrical or net not in drivers or frozen[rt.flat.ids.get(net, 0)]:
        continue
    driver, pin = drivers[net]
    if driver.attributes:
        continue
    moving = [(c.name, p, lib.cells[c.type].pins[p].capacitance) for c, p in edges if c.name in eligible]
    slack = min([eligible.get(driver.name, float('inf')), *(eligible[inst] for inst, _, _ in moving)])
    if len(moving) >= 12 and slack < 1.2:
        raw.append((slack, net, moving))
raw.sort()
print('candidates', [(round(s, 4), n, len(m)) for s, n, m in raw], flush=True)
for buffer in _delay_buffers(nl, rt, lib)[::-1]:
    if not any(tag in buffer.name for tag in ('__buf_', '__clkbuf_')):
        continue
    output = buffer.pins[buffer.output_pins[0]]
    if output.max_capacitance is None or output.max_capacitance < 0.15:
        continue
    for factor in (0.60, 0.35):
        cap = output.max_capacitance * factor
        groups = []
        for _, net, moving in raw[:16]:
            pins = []
            load = 0
            for name, pin, value in moving:
                if pins and load + value > cap:
                    groups.append((net, pins, pins))
                    pins, load = [], 0
                pins.append((name, pin))
                load += value
            if pins:
                groups.append((net, pins, pins))
        repaired, view = _buffer_branches(nl, timing, groups, buffer, _names(nl))
        trial = RecoveryTiming(repaired, view, lib, cons)
        valid, report = trial.check(rt.electrical)
        print(buffer.name, factor, len(groups), valid, report.tolist(), flush=True)
        if valid and report[1] < baseline[1] - 1:
            _, repaired_functional = _views(repaired, lib)
            proof = sequential_equiv_matched(functional.to_aig(lib), repaired_functional.to_aig(lib), 8000)
            print('good', analyze(view, lib, cons).min_period, repaired.area(lib), proof.status, flush=True)
            print('power', estimate_power(repaired_functional, lib, cons, physical=repaired), flush=True)
            raise SystemExit(0)
