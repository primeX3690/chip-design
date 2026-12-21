"""Run EvoHDL's Bayesian tuner and CEM/Q-learning on an actual design cone."""

import json
import shutil
import struct

import numpy as np

from evohdl.ai_tuner import Tuner, tune_tile
from evohdl.eda import native, native_hier
from evohdl.eda.aig import Aig
from evohdl.eda.flow import run_flow
from evohdl.eda.netlist import CONST0, CONST1, Netlist
from evohdl.eda.opt import share_mux_decoders
from evohdl.eda.sta import Constraints, estimate_power
from evohdl.eda.techmap import techmap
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
        if aig.depth() <= 64 or len(nodes) <= 384:
            return aig
        budget = 384
    else:
        budget = 1200
    start = max(0, (len(nodes) - budget) // 2)
    window = nodes[start:start + budget]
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


def tile_netlist(payload, hierarchical_lib, aig):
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
    return netlist


def export_tile(payload, hierarchical_lib, aig, output):
    netlist = tile_netlist(payload, hierarchical_lib, aig)
    output.write_text(netlist.to_verilog(hierarchical_lib.lib), encoding="utf-8")


def optimize(work, lib):
    aig = read_blif((work / "cone.blif").read_text(encoding="utf-8"))
    aig.inputs.sort(key=lambda port: int(port[0][1:]))
    aig.outputs.sort(key=lambda port: int(port[0][1:]))
    ands, depth = aig.num_ands(), aig.depth()
    if not native_hier.available():
        raise RuntimeError("build the EvoHDL native kernel before running the suite")
    cec_checker.INVALID_LOG = work / "invalid_candidates.jsonl"
    hl = native_hier.HierLib(lib, power_priority=True)
    proxy = training_window(aig)
    nat = native.to_native(proxy)
    period = 50.0
    params = {"period": period, "freq_mhz": 1000 / period, "jobs": 1,
              "size_iters": 3, "global_size": 0, "conflict": 256, "effort": 0,
              "max_cuts": 8, "recovery": 4, "w_power": 12}
    diagnostic = {"cone_ands": ands, "training_ands": proxy.num_ands(), "seed": 7}
    store = str(work / "search.evt")
    objective = "area_power"
    env = PPAEnv(hl, nat, params, store_path=store, objective=objective, horizon=2)
    agent = BudgetAgent(seed=7)
    try:
        diagnostic["rl"] = agent.train(env, episodes=2, verbose=True)
        rl_params = agent.params_for(params, period)
    except RuntimeError as error:
        diagnostic["rl_error"] = str(error)
        rl_params = params
    tuner = Tuner(objective=objective, seed=7, n_init=2, fixed={"target_delay": period})
    tuned, history, _ = tune_tile(hl, nat, params, trials=3, objective=objective, seed=7,
                                  target=period, store_path=store, tuner=tuner)
    diagnostic["bayesian"] = history

    recipes = {"default": params, "rl": rl_params, "bayesian": tuned,
               "area": {**params, "pareto_k": 0}}
    whole = native.to_native(aig) if proxy is not aig else nat
    large = ands > 100_000
    local_proof = ands <= 4000 and depth <= 64
    # Reuse one bounded Boolean optimization across the full-cone recipes.
    optimized = whole
    alternatives = {}
    if not large:
        kernel = native.load()
        if ands > 40_000:
            rewritten = whole.derive(kernel.evo_rewrite(whole.h, 4, 8, 1, 0))
            optimized = rewritten.derive(kernel.evo_balance(rewritten.h))
        else:
            optimized = whole.derive(kernel.evo_optimize(whole.h, 2, 1, 0.003))
        alternative = share_mux_decoders(aig)
        if alternative is not aig:
            decoded = native.to_native(alternative)
            recipes["shared_mux"] = recipes["area"]
            alternatives["shared_mux"] = decoded
            if ands <= 40_000:
                recipes["shared_mux_optimized"] = recipes["area"]
                alternatives["shared_mux_optimized"] = decoded.derive(kernel.evo_optimize(decoded.h, 2, 1, 0.003))
    candidates = []
    native_defaults = native_hier.default_params()
    seen = set()
    for name, recipe in recipes.items():
        if large and name == "area":
            continue
        knobs = {**recipe, "period": period, "size_target": period, "map_target": period,
                 "unc": 0, "lec": int(local_proof)}
        if large:
            knobs.update(max_cuts=min(4, knobs["max_cuts"]), pareto_k=1, recovery=2)
        elif ands > 40_000:
            knobs.update(max_cuts=min(6, knobs["max_cuts"]), recovery=2)
        record = str(work / f"{name}.evt")
        structure = alternatives.get(name, optimized)
        signature = (structure.h, tuple(knobs.get(key, default) for key, default in native_defaults.items()))
        if signature in seen:
            continue
        seen.add(signature)
        result = native_hier.run_tile(hl, structure, knobs, record)
        if result.get("rc") != 0:
            continue
        metrics = {"period_ns": result["min_period_ns"], "target_ns": period, "wns_ns": result["wns_ns"],
                   "area_um2": result["area_um2"], "switching_mw": result["dyn_uw"] / 1000,
                   "power_mw": (result["dyn_uw"] + result["leak_uw"]) / 1000}
        candidates.append({"recipe": name, "id": result["id"], "lec": result["lec"],
                           "cost": objective_value(metrics, objective), **metrics})
    diagnostic.update(objective=objective, candidates=candidates)
    eligible = [candidate for candidate in candidates if candidate["lec"] == 1]
    if not eligible:
        # Large cones and exhausted trial proofs still require the independent
        # proof of the emitted netlist in the synthesis worker.
        eligible = [candidate for candidate in candidates if candidate["lec"] == 2]
    if not eligible:
        (work / "tuning.json").write_text(json.dumps(diagnostic, indent=2), encoding="utf-8")
        raise RuntimeError("no eligible native tile mapping")
    winner = min(eligible, key=lambda candidate: candidate["cost"])
    record = str(work / f"{winner['recipe']}.evt")
    payload = native_hier.store_get(record, 1, int(winner["id"], 16))
    netlist = tile_netlist(payload, hl, aig)
    diagnostic["winner"] = winner["recipe"]
    if ands <= 1500 and depth <= 64:
        # Small cones can afford a second structural cover and a common
        # power estimate over both complete combinational netlists.
        alternative = run_flow(aig, lib, name=netlist.name, effort=1, period=period, remap_iters=2,
                               remap_chains=0, prune=False, perturb=False, conflict_limit=256)
        if alternative["verified"] == "EQUIVALENT":
            constraints = Constraints(period=period)

            def cover_cost(cover, slack, delay):
                power = estimate_power(cover, lib, constraints)
                metrics = {"area_um2": cover.area(lib), "period_ns": delay, "target_ns": period,
                           "wns_ns": slack, "power_mw": power["total_uW"] / 1000,
                           "switching_mw": power["dynamic_uW"] / 1000}
                return objective_value(metrics, objective)

            tile_cost = cover_cost(netlist, winner["wns_ns"], winner["period_ns"])
            choice_cost = cover_cost(alternative["netlist"], alternative["wns"], alternative["min_period"])
            diagnostic["cover_costs"] = {winner["recipe"]: tile_cost, "structural_choices": choice_cost}
            if choice_cost < tile_cost:
                netlist = alternative["netlist"]
                diagnostic["winner"] = "structural_choices"
    elif ands <= 1500 and shutil.which("sta"):
        # Deep, small cones can change vectorless activity substantially after
        # rewriting. Compare the optimized cover with a cover of the input AIG.
        from benchmarks.industry_ppa_assets import Design
        from tapeout_picorv32.synthesize import measure

        raw = techmap(aig, lib, objective="area", name=netlist.name)
        design = Design(netlist.name, "sky130", netlist.name, ())
        signoff = {}
        for label, cover in (("optimized_cover", netlist), ("raw_cover", raw)):
            (work / f"{label}.v").write_text(cover.to_verilog(lib), encoding="utf-8")
            try:
                metrics = measure(work, label, design, period)
            except RuntimeError:
                continue
            if any(metrics[key] is None for key in ("power_mw", "wns_ns", "critical_path_ns")):
                continue
            metrics.update(area_um2=cover.area(lib), period_ns=metrics["critical_path_ns"], target_ns=period)
            signoff[label] = {**metrics, "cost": objective_value(metrics, objective)}
        diagnostic["cover_signoff"] = signoff
        if len(signoff) == 2 and signoff["raw_cover"]["cost"] < signoff["optimized_cover"]["cost"]:
            netlist = raw
            diagnostic["winner"] = "raw_cover"
    (work / "tuning.json").write_text(json.dumps(diagnostic, indent=2), encoding="utf-8")
    (work / "evohdl-cone.v").write_text(netlist.to_verilog(lib), encoding="utf-8")
