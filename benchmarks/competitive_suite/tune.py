"""Run EvoHDL's Bayesian tuner and CEM/Q-learning on an actual design cone."""

import json
import struct

import numpy as np

from evohdl.ai_tuner import Tuner, tune_tile
from evohdl.eda import native, native_hier
from evohdl.eda.aig import Aig
from evohdl.eda.netlist import CONST0, CONST1, Netlist
from evohdl.rl_ppa_agent import PPAEnv, RLAgent, objective_value
from verification.blif import read_blif
from verification import cec_checker


class BudgetAgent(RLAgent):
    def cem_warm_start(self, env, iters=1, pop=3, elite=2):
        return super().cem_warm_start(env, iters=iters, pop=pop, elite=elite)


def training_window(aig):
    """Take a deterministic interior window and expose its cross-window fanins."""
    nodes = [i for i, kind in enumerate(aig.kind) if kind == "a"]
    if len(nodes) <= 4000 and len(aig.inputs) <= 512:
        return aig
    start = max(0, (len(nodes) - 1200) // 2)
    window = nodes[start:start + 1200]
    proxy = Aig()
    values = {0: 0}

    def translate(literal):
        node = literal >> 1
        if node not in values:
            values[node] = proxy.new_input(f"boundary_{node}")
        return values[node] ^ (literal & 1)

    for node in window:
        values[node] = proxy.AND(translate(aig.f0[node]), translate(aig.f1[node]))
    endpoints = set(window)
    for node in window:
        endpoints.discard(aig.f0[node] >> 1)
        endpoints.discard(aig.f1[node] >> 1)
    for node in sorted(endpoints):
        proxy.add_output(f"sink_{node}", values[node])
    return proxy.cleanup()


def export_tile(payload, hierarchical_lib, aig, output):
    """Read the native TK_MAPPED TNl record and retain the original port ordering."""
    if payload is None:
        raise ValueError("native tile has no mapped record")
    nnets, cell_count, flops = struct.unpack_from("<i4xi4xi4x", payload)
    position = 24

    def vector(dtype):
        nonlocal position
        count, = struct.unpack_from("<Q", payload, position)
        position += 8
        values = np.frombuffer(payload, dtype=dtype, count=count, offset=position)
        position += (values.nbytes + 7) & ~7
        return values

    types, fanins, outputs, ff_types, ff_outputs, ff_inputs, pi = (vector("<i4") for _ in range(7))
    vector("<f8")  # input delays
    po = vector("<i4")
    if flops or any(map(len, (ff_types, ff_outputs, ff_inputs))):
        raise ValueError("state must be handled by the surrounding Verilog wrapper")
    if len(types) != cell_count or len(outputs) != cell_count or nnets != 2 + len(pi) + cell_count:
        raise ValueError("invalid native combinational netlist dimensions")

    lib = hierarchical_lib.lib
    netlist = Netlist("evohdl_industry_cone")
    netlist.inputs = [name for name, _ in aig.inputs]
    netlist.outputs = [name for name, _ in aig.outputs]
    nets = {0: CONST0, 1: CONST1, **dict(zip(pi, netlist.inputs, strict=True))}
    for cell_index, output_index, pins in zip(types, outputs, fanins.reshape(cell_count, 6), strict=True):
        model = lib.cells[hierarchical_lib.tl.cell_names[cell_index]]
        out_pin, = model.output_pins
        net = f"mapped_net_{output_index}"
        connections = {pin: nets[pins[i]] for i, pin in enumerate(model.input_pins)}
        netlist.add_cell(model.name, {**connections, out_pin: net})
        nets[output_index] = net
    netlist.aliases.update({name: nets[index] for name, index in zip(netlist.outputs, po, strict=True)})
    output.write_text(netlist.to_verilog(lib), encoding="utf-8")


def optimize(work, lib):
    aig = read_blif((work / "cone.blif").read_text(encoding="utf-8"))
    aig.inputs.sort(key=lambda port: int(port[0][1:]))
    aig.outputs.sort(key=lambda port: int(port[0][1:]))
    if not native_hier.available():
        raise RuntimeError("build the EvoHDL native kernel before running the suite")
    cec_checker.INVALID_LOG = work / "invalid_candidates.jsonl"
    hl = native_hier.HierLib(lib)
    proxy = training_window(aig)
    nat = native.to_native(proxy)
    period = 50.0
    params = {"period": period, "freq_mhz": 1000 / period, "jobs": 1,
              "size_iters": 3, "global_size": 0, "conflict": 3000}
    diagnostic = {"cone_ands": aig.num_ands(), "training_ands": proxy.num_ands(), "seed": 7}
    store = str(work / "search.evt")
    env = PPAEnv(hl, nat, params, store_path=store, objective="edap", horizon=2)
    agent = BudgetAgent(seed=7)
    try:
        diagnostic["rl"] = agent.train(env, episodes=2, verbose=True)
        rl_params = agent.params_for(params, env.base["period_ns"])
    except RuntimeError as error:
        diagnostic["rl_error"] = str(error)
        rl_params = params
    tuner = Tuner(objective="pdap", seed=7, n_init=2)
    tuned, history, _ = tune_tile(hl, nat, params, trials=3, objective="pdap", seed=7, store_path=store, tuner=tuner)
    diagnostic["bayesian"] = history

    candidates = []
    recipes = {"default": params, "rl": rl_params, "bayesian": tuned}
    for name, knobs in recipes.items():
        record = str(work / f"{name}.evt")
        result = native_hier.run_tile(hl, nat, {**knobs, "lec": 1, "conflict": 20000}, record)
        if result.get("rc") == 0:
            metrics = {"period_ns": result["min_period_ns"], "area_um2": result["area_um2"],
                       "power_mw": (result["dyn_uw"] + result["leak_uw"]) / 1000}
            candidates.append({"recipe": name, "id": result["id"], "lec": result["lec"],
                               "edap": objective_value(metrics), **metrics})
    diagnostic["candidates"] = candidates
    verified = [candidate for candidate in candidates if candidate["lec"] == 1]
    if not verified:
        (work / "tuning.json").write_text(json.dumps(diagnostic, indent=2), encoding="utf-8")
        raise RuntimeError("no candidate passed the native tile proof")
    winner = min(verified, key=lambda candidate: candidate["edap"])
    diagnostic["winner"] = winner["recipe"]
    record = str(work / f"{winner['recipe']}.evt")
    tile_id = winner["id"]
    if proxy is not aig:
        # Transfer the mapper and sizing weights and use the full design's clock target.
        whole = native.to_native(aig)
        knobs = {**recipes[winner["recipe"]], "period": period, "size_target": period, "map_target": period,
                 "effort": 0, "unc": 0, "lec": 0}
        if aig.num_ands() > 100_000:
            knobs["max_cuts"] = min(4, knobs.get("max_cuts", 4))
            knobs["pareto_k"] = min(1, knobs.get("pareto_k", 1))
        record = str(work / "full-cone.evt")
        full = native_hier.run_tile(hl, whole, knobs, record)
        diagnostic["full_cone_mapping"] = {"knobs": knobs, "metrics": full}
        (work / "tuning.json").write_text(json.dumps(diagnostic, indent=2), encoding="utf-8")
        if full.get("rc") != 0:
            raise RuntimeError("tuned mapping failed on the full cone")
        tile_id = full["id"]
    (work / "tuning.json").write_text(json.dumps(diagnostic, indent=2), encoding="utf-8")
    payload = native_hier.store_get(record, 1, int(tile_id, 16))
    export_tile(payload, hl, aig, work / "evohdl-cone.v")
