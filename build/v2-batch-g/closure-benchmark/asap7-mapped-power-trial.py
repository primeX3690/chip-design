from collections import defaultdict
from dataclasses import replace
from itertools import permutations
from pathlib import Path
import random
import re
import sys

sys.path.insert(0, str(Path.cwd()))
from benchmarks.run_v2_batch_g import _netlist, _views
from evohdl.eda import native
from evohdl.eda.area_recovery import RecoveryTiming, _cell_models, _locked
from evohdl.eda.liberty import load_liberty
from evohdl.eda.sta import Constraints, estimate_power

work = Path(__file__).resolve().parent
lib = load_liberty(work / "asap7-shared-mux/corner.lib")
nl = _netlist(work / "asap7-power-rerun/batch-g.v", lib)
timing, functional = _views(nl, lib)
cons = Constraints(period=5, clock_port="clk", default_load=0.01, wire_model="none")
rt = RecoveryTiming(nl, timing, lib, cons)
_, original = rt.check(critical=True)
base = estimate_power(functional, lib, cons, physical=nl)
tables, usable = _cell_models(lib, rt.flat, nl)
locked, _ = _locked(nl, rt.flat, lib, usable)

rng = random.Random(1)
held = {name: (1 << 64) - 1 if re.search(r"(_n|n)(\[|$)", name, re.IGNORECASE) else 0
        for name in functional.inputs if re.search(r"rst|reset", name, re.IGNORECASE)}
vecs = [[held[name] if name in held else rng.getrandbits(64) for name in functional.inputs] for _ in range(64)]
toggles = native.netlist_toggles(functional, lib, vecs, 64)

choices = defaultdict(list)
for kind, ok, bits in zip(rt.flat.tl.cell_names, usable, tables):
    cell = lib.cells[kind]
    inputs = cell.input_pins
    width = len(inputs)
    if not ok or not 1 <= width <= 4:
        continue
    truth = int(bits)
    for order in permutations(range(width)):
        rotated = 0
        for vector in range(1 << width):
            assignment = sum(((vector >> order[pin]) & 1) << pin for pin in range(width))
            rotated |= ((truth >> assignment) & 1) << vector
        choices[(width, rotated)].append((cell, order))

def select(max_area):
    ranked = []
    for c, block, slack in zip(rt.flat.comb, locked, rt.setup_slack):
        if block or slack < 0.05:
            continue
        old = lib.cells[c.type]
        pins = old.input_pins
        if not 1 <= len(pins) <= 4:
            continue
        nets = [nl.resolve(c.pins[p]) for p in pins]
        activities = [toggles.get(net, 0) for net in nets]
        truth = int(tables[rt.flat.tl.cidx[c.type]])
        budget = sum(t * old.pins[p].capacitance for p, t in zip(pins, activities))
        best = None
        for cell, order in choices[(len(pins), truth)]:
            if cell.area - old.area > max_area:
                continue
            cost = sum(activities[i] * cell.pins[p].capacitance for p, i in zip(cell.input_pins, order))
            if cost < budget:
                best = cell, order, cost
                budget = cost
        if best is None:
            continue
        cell, order, cost = best
        if cell.name == c.type:
            continue
        original_cost = sum(t * old.pins[p].capacitance for p, t in zip(pins, activities))
        connections = {pin: nets[index] for pin, index in zip(cell.input_pins, order)}
        connections[cell.output_pins[0]] = c.pins[old.output_pins[0]]
        ranked.append((original_cost - cost, c.name, replace(c, type=cell.name, pins=connections)))
    return sorted(ranked, key=lambda opt: (-opt[0], opt[1]))

print('before', base['total_uW'], original.tolist(), flush=True)
for extra in (0.0, 0.03, 0.06):
    trials = select(extra)
    potential = sum(gain for gain, _, _ in trials) / (63 * 64) * 0.5 * lib.voltage**2 * 200
    print(extra, len(trials), 'potential uW', potential, flush=True)
    if not trials or potential < .21:
        continue
    physical, view = nl, timing
    accepted = 0
    for pos in range(0, len(trials), 32):
        batch = {name: c for _, name, c in trials[pos:pos + 32]}
        n = replace(physical, cells=[batch.get(c.name, c) for c in physical.cells])
        t = replace(view, cells=[batch.get(c.name, c) for c in view.cells])
        trial = RecoveryTiming(n, t, lib, cons)
        safe, measures = trial.check(rt.electrical)
        if safe and measures[1] <= original[1] + 1e-12:
            physical, view = n, t
            accepted += len(batch)
    _, function = _views(physical, lib)
    out = estimate_power(function, lib, cons, physical=physical)['total_uW']
    print(extra, 'accepted', accepted, 'power', out, 'area', physical.area(lib), flush=True)
