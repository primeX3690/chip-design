from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd()))
from benchmarks.industry_ppa_netlist import read_mapped_module
from benchmarks.run_industry_ppa import CONE, read_blif
from benchmarks.run_v2_batch_g import _measure, _views
from evohdl.eda.area_recovery import RecoveryTiming, _logic_edits
from evohdl.eda.liberty import load_liberty
from evohdl.eda.netlist import CONST0, CONST1
from evohdl.eda.opt import balance, optimize, restyle_xor, share_mux_decoders
from evohdl.eda.sta import Constraints
from evohdl.eda.techmap import techmap

work = Path(__file__).resolve().parent / "asap7-shared-mux"
lib = load_liberty(work / "corner.lib")
wrap = json.loads((work / "pico/wrapper.json").read_text(encoding="utf-8"))["modules"]["picorv32"]
cons = Constraints(period=5, clock_port="clk", default_load=0.01, wire_model="none")

def attach(mapped):
    module = deepcopy(wrap)
    boundary = module["cells"].pop("evohdl_logic")["connections"]
    nets = {CONST0: "0", CONST1: "1", **{p: boundary[p][0] for p in mapped.inputs}}
    aliases = {}
    for output in mapped.outputs:
        bit = boundary[output][0]
        net = mapped.resolve(output)
        if net in nets:
            if nets[net] != bit:
                aliases[bit] = nets[net]
        else:
            nets[net] = bit

    def resolve(bit):
        while bit in aliases:
            bit = aliases[bit]
        return bit

    maxbit = 1 + max(bit for row in module["netnames"].values() for bit in row["bits"] if isinstance(bit, int))
    def pick(net):
        return resolve(nets.setdefault(mapped.resolve(net), maxbit + len(nets)))

    for c in mapped.cells:
        module["cells"][f"evohdl_logic.{c.name}"] = {"type": c.type, "connections": {
            pin: [pick(net)] for pin, net in c.pins.items()}}
    for conn in module["ports"].values():
        conn["bits"] = [resolve(bit) for bit in conn["bits"]]
    for cell in module["cells"].values():
        for pin, bits in cell["connections"].items():
            cell["connections"][pin] = [resolve(bit) for bit in bits]
    return read_mapped_module(module, "picorv32", lib)

def try_map(label, graph, cells=lib):
    mapped = techmap(graph, cells, "area", CONE)
    n = attach(mapped)
    t, f = _views(n, lib)
    rt = RecoveryTiming(n, t, lib, cons)
    _, old = rt.check()
    before = _measure(n, lib, t, f, cons)
    accepted = 0
    for _ in range(3):
        modified, view, (swaps, _) = _logic_edits(n, t, rt, lib, "switching")
        if not swaps:
            break
        trial = RecoveryTiming(modified, view, lib, cons)
        safe, values = trial.check(rt.electrical)
        if not safe or values[1] > old[1] + 1e-12:
            break
        n, t, rt = modified, view, trial
        accepted += swaps
    _, f = _views(n, lib)
    print(label, graph.num_ands(), accepted, before, _measure(n, lib, t, f, cons), flush=True)

raw = read_blif((work / "pico/cone.blif").read_text(encoding="utf-8"))
decoded = share_mux_decoders(raw)
optimized = optimize(decoded, effort=2, rounds=2)
if "--cap-costs" in sys.argv:
    for weight in (6, 16, 32, 64):
        cells = {name: replace(cell, area=cell.area + weight * sum(cell.pins[p].capacitance for p in cell.input_pins))
                 if not cell.is_ff and not cell.clock_gate else cell for name, cell in lib.cells.items()}
        score_lib = replace(lib, name=f"{lib.name}_load_cost_{weight}", cells=cells)
        try_map(f"pin-load mapping cost {weight}", optimized, score_lib)
else:
    try_map("control", optimized)
    try_map("fractional-drive inverter", optimized, lib.without(["INVx1_ASAP7_75t_R"]))
    try_map("balanced native optimization", balance(optimized))
    try_map("optimized raw", optimize(raw, effort=2, rounds=3))
    try_map("rewritten XOR", optimize(restyle_xor(decoded), effort=2, rounds=2))
    try_map("shared decoders after optimization", share_mux_decoders(optimize(raw, effort=2, rounds=3)))
