from dataclasses import replace
from itertools import combinations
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

root = Path(__file__).resolve().parent / "asap7-power-rerun"
lib = load_liberty(root / "corner.lib")
nl = _netlist(root / "batch-g.v", lib)
timing, functional = _views(nl, lib)
cons = Constraints(period=5, clock_port="clk", default_load=0.01, wire_model="none")
rt = RecoveryTiming(nl, timing, lib, cons)
_, report = rt.check(critical=True)
base = estimate_power(functional, lib, cons, physical=nl)
print('before', base, report.tolist(), flush=True)
_, usable = _cell_models(lib, rt.flat, nl)
locked, _ = _locked(nl, rt.flat, lib, usable)

rng = random.Random(1)
held = {n: (1 << 64) - 1 if re.search(r"(_n|n)(\[|$)", n, re.IGNORECASE) else 0
        for n in functional.inputs if re.search(r"rst|reset", n, re.IGNORECASE)}
vecs = [[held[n] if n in held else rng.getrandbits(64) for n in functional.inputs] for _ in range(64)]
toggles = native.netlist_toggles(functional, lib, vecs, 64)
pairs = {}
choices = []
for c, block, slack in zip(rt.flat.comb, locked, rt.setup_slack):
    if block or slack < 0.12:
        continue
    cell = lib.cells[c.type]
    pins = cell.input_pins
    if c.type not in pairs:
        tt = cell.truth_table()
        matches = []
        for i, j in combinations(range(len(pins)), 2):
            b = (1 << i) | (1 << j)
            if all(((tt >> v) ^ (tt >> (v ^ b))) & 1 == 0 for v in range(1 << len(pins))
                   if (v & b) not in (0, b)):
                matches.append((pins[i], pins[j]))
        pairs[c.type] = matches
    best = 0
    pair = None
    for a, b in pairs[c.type]:
        ta, tb = (toggles.get(nl.resolve(c.pins[p]), 0) for p in (a, b))
        gain = (ta - tb) * (cell.pins[a].capacitance - cell.pins[b].capacitance)
        if gain > best:
            best, pair = gain, (a, b)
    if pair:
        a, b = pair
        choices.append((best, c.name, {a: c.pins[b], b: c.pins[a]}))
choices.sort(key=lambda row: (-row[0], row[1]))
print('candidates', len(choices), 'ideal uW', sum(s for s, *_ in choices) / (63 * 64) * .5 * lib.voltage**2 * 200,
      flush=True)

def update(original, changes):
    return replace(original, cells=[replace(c, pins={**c.pins, **changes[c.name]}) if c.name in changes else c
                                    for c in original.cells])

for size in (len(choices), 100, 50, 20):
    if size == 0:
        break
    accepted = 0
    physical, view = nl, timing
    for i in range(0, len(choices), size):
        changes = {name: pins for _, name, pins in choices[i:i+size]}
        candidate, cand_view = update(physical, changes), update(view, changes)
        trial = RecoveryTiming(candidate, cand_view, lib, cons)
        valid, metrics = trial.check(rt.electrical)
        if valid and metrics[1] <= report[1] + 1e-12:
            physical, view = candidate, cand_view
            accepted += len(changes)
    _, function = _views(physical, lib)
    result = estimate_power(function, lib, cons, physical=physical)
    print(size, accepted, result, 'delta', result['total_uW'] - base['total_uW'], flush=True)
