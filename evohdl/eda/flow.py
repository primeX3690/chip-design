"""flow.py -- the end-to-end native flow on one AIG: optimize -> verify -> map -> verify -> STA -> power."""
from __future__ import annotations

import time
from typing import Optional

from evohdl.eda.aig import Aig
from evohdl.eda.cec import CecResult, bmc_equiv, combinational_equiv, sequential_equiv_matched
from evohdl.eda.liberty import Library
from evohdl.eda.netlist import Netlist
from evohdl.eda.opt import balance, optimize, restyle_xor
from evohdl.eda.sizing import drive_families, size_for_timing
from evohdl.eda.sta import Constraints, analyze, estimate_power, parse_sdc
from evohdl.eda.choices import build_choice_network
from evohdl.eda.techmap import TechMapper, techmap

FLOW_VERSION = "eda-flow-1"


def sim_check(a: Aig, b: Aig, nbits: int = 4096, seed: int = 11) -> CecResult:
    """Random-simulation comparison (outputs and next-state functions). NEVER a proof: a pass is reported as
    status SIM_ONLY, a mismatch is a real NOT_EQUIVALENT with the failing pattern as counterexample."""
    ins = a.random_patterns(nbits, seed)
    st = {l["name"]: v for l, v in zip(a.latches, [__import__("random").Random(seed + i).getrandbits(nbits)
                                                    for i in range(len(a.latches))])}
    oa, na, _ = a.simulate(ins, st, nbits)
    ob, nb, _ = b.simulate(ins, st, nbits)
    for k in oa:
        if oa[k] != ob.get(k):
            bit = ((oa[k] ^ ob[k]) & -(oa[k] ^ ob[k])).bit_length() - 1
            return CecResult("NOT_EQUIVALENT", "random-sim", f"output {k} differs", {n: (v >> bit) & 1 for n, v in ins.items()})
    for k in na:
        if na[k] != nb.get(k):
            return CecResult("NOT_EQUIVALENT", "random-sim", f"next-state of {k} differs")
    return CecResult("SIM_ONLY", f"random-sim-{nbits}", "no difference found in random simulation (NOT a proof)")


def verify(a: Aig, b: Aig, conflict_limit: int = 8000, bmc_k: int = 8) -> CecResult:
    """Strongest check available within the conflict budget: combinational SAT miter; sequential latch-matched proof,
    else bounded BMC; if the solver gives up (UNKNOWN) fall back to random simulation and say so (SIM_ONLY)."""
    if not a.latches and not b.latches:
        r = combinational_equiv(a, b, conflict_limit)
    else:
        r = sequential_equiv_matched(a, b, conflict_limit)
        if r.status != "EQUIVALENT":
            bm = bmc_equiv(a, b, bmc_k, conflict_limit)
            if bm.status == "EQUIVALENT":
                bm.reason = f"latch-matched proof failed ({r.reason or r.status}); {bm.reason}"
            r = bm
    if r.status == "UNKNOWN":
        s = sim_check(a, b)
        s.reason = f"SAT gave up ({r.reason}); {s.reason}"
        return s
    return r


_PAR = None


def _par_start(i: int):
    todo, map_lib, objective, name = _PAR
    c = todo[i][1]()
    return c, techmap(c, map_lib, objective, name)


def _noisy_lib(lib: Library, seed: int, eps: float) -> Library:
    """Copy of `lib` whose cell areas are jittered by +-eps: the mapper's area-flow/recovery then breaks ties differently and lands in a
    different local optimum. Netlists keep the real cell names, so the true area is always re-measured on the real library."""
    import copy
    import random
    r = random.Random(seed)
    l2 = copy.copy(lib)
    l2.cells = {}
    for n, c in lib.cells.items():
        c2 = copy.copy(c)
        c2.area = c.area * (1 + eps * (2 * r.random() - 1))
        l2.cells[n] = c2
    return l2


_PARC = None


def _par_chain(i):
    return _PARC(i)


def run_flow(aig: Aig, lib: Library, name: str = "top", effort: int = 2, objective: str = "area",
             period: float = 2.0, sdc_text: Optional[str] = None, conflict_limit: int = 8000,
             alts: Optional[list] = None, remap_iters: Optional[int] = None, remap_chains: Optional[int] = None, skip_starts=None, prune: bool = True, perturb: bool = True, jobs: int = 1, fast: bool = False, target_period: Optional[float] = None, wire_model: str = "flat", power_options=None,
             retiming: bool = False, scan_chains: int = 0, floorplan=None, spef=None) -> dict:
    """`alts`: functionally identical alternative elaborations of the same source (elaborate.elaborate_variants()[1:]).
    They only add start points to the multi-start; the result is always verified against `aig`, never against an alt."""
    t0 = time.time()
    from evohdl.eda import native as _nat0
    if remap_iters is None:                    # the native kernel makes more strict-win remap iterations affordable
        remap_iters = 12 if _nat0.available() else 5
    before = aig.cleanup()
    map_lib = lib
    if objective == "delay":
        # map with the smallest drive of every function and let size_for_timing upsize only the critical path: mapping on
        # nominal delay picks _4 cells everywhere (3-4x area for ~no timing gain)
        fam = drive_families(lib)
        map_lib = lib.without([n for names in fam.values() for n in names[1:]])
    floorplan_data = None
    if floorplan:
        from evohdl.eda.phys_aware import estimate_wires, read_def
        floorplan_data = read_def(floorplan)
    if objective == "area":
        key = lambda n: (n.area(lib), len(n.cells))
    else:
        def key(n):
            cons = parse_sdc(sdc_text, n) if floorplan_data and sdc_text else Constraints(period=period, clock_port=n.clock)
            loads = estimate_wires(n, lib, floorplan_data)[0] if floorplan_data else None
            return analyze(n, lib, cons, loads).min_period, n.area(lib)
    # multi-start: mapping is structure-sensitive, so map several equivalent structures (heavy optimization, light
    # optimization, un-optimized) and keep the best; then map a choice network built from all of them.
    structs, seen = [], set()
    fp = lambda c: hash((tuple(c.f0), tuple(c.f1)))
    stages: dict = {}
    trace: list = []
    remap_trace: list = []
    skip = set(skip_starts or ())
    if fast:                                  # speed profile: heavy-optimized starts only, <=2 remap iterations (see PPA/RUNTIME report for the area cost)
        remap_iters = min(remap_iters, 2)
    if prune and skip_starts is None and objective == "area":
        from evohdl.eda.selector import skip_labels            # learned start-pruning (area objective only: trained on area traces)

    def timed(stage, f, *args, **kw):
        t = time.time()
        r = f(*args, **kw)
        stages[stage] = stages.get(stage, 0.0) + time.time() - t
        return r

    # labelled start structures; `skip_starts` (learned pruning, see evohdl.eda.selector) drops whole labels
    cands = []          # (label, thunk)
    cands.append(("heavy", lambda: optimize(before, effort=effort)))
    if effort >= 2:
        cands.append(("light", lambda: optimize(before, effort=1)))
    cands.append(("raw", lambda: before))
    if effort >= 2 and before.num_ands() <= 6000:             # alternative XOR form -> different sharing -> different mapping
        alt = restyle_xor(before)
        if fp(alt) != fp(before):
            cands += [("xor_heavy", lambda: optimize(alt, effort=effort)), ("xor_light", lambda: optimize(alt, effort=1)),
                      ("xor_raw", lambda: alt)]
    for i, a_alt in enumerate(alts or []):
        a_alt = a_alt.cleanup()
        cands += [(f"v{i}_heavy", lambda a_alt=a_alt: optimize(a_alt, effort=effort)), (f"v{i}_raw", lambda a_alt=a_alt: a_alt)]
        if effort >= 2 and a_alt.num_ands() <= 6000:
            cands.append((f"v{i}_light", lambda a_alt=a_alt: optimize(a_alt, effort=1)))
    if prune and skip_starts is None and objective == "area" or fast:
        skip = set(skip)
    if prune and skip_starts is None and objective == "area":
        from evohdl.eda.selector import features, skip_labels_tree
        _lab = [l for l, _ in cands]
        skip = skip_labels_tree(features(aig.num_ands(), aig.depth(), len(aig.inputs), 1 + len(alts or [])), _lab)     # regression-tree model
        if skip is None:                                                                                              # no model file: size-bucket lookup
            skip = skip_labels(before.num_ands(), _lab)
    if fast:
        skip |= {l for l, _ in cands if not l.endswith("heavy")}
    labels = {}
    best_aig, nl = None, None
    mapped: list = []                                       # (structure, its mapped netlist) for the timing-budget choice
    todo = [(l, t) for l, t in cands if l not in skip]
    if jobs > 1 and len(todo) > 1:
        # process-parallel starts: each (optimize -> map) runs in a forked worker; results are merged in the original order,
        # so the outcome is identical to the sequential run (same dedup, same tie-breaking)
        import multiprocessing as mp
        global _PAR
        _PAR = (todo, map_lib, objective, name)
        t_par = time.time()
        with mp.get_context("fork").Pool(min(jobs, len(todo))) as pool:
            outs = pool.map(_par_start, range(len(todo)))
        stages["parallel_starts"] = time.time() - t_par
        pairs = [(todo[i][0], c, n_c) for i, (c, n_c) in enumerate(outs)]
    else:
        pairs = []
        for label, thunk in todo:
            c = timed("optimize", thunk)
            pairs.append((label, c, None))
    for label, c, n_c in pairs:
        k = fp(c)
        if k in seen:
            continue
        seen.add(k)
        structs.append(c)
        labels[id(c)] = label
        if n_c is None:
            n_c = timed("map", techmap, c, map_lib, objective, name)
        trace.append({"start": label, "ands": c.num_ands(), "area": round(n_c.area(lib), 3)})
        mapped.append((c, n_c))
        if nl is None or key(n_c) < key(nl):
            best_aig, nl = c, n_c
    win_start = labels.get(id(best_aig))
    from evohdl.eda import native as _native
    _choice_lim = 10 ** 9 if _native.available() else 12000       # v10: the C++ choice builder + class-aware mapper have no node cap
    if not before.latches and before.num_ands() <= _choice_lim:
        try:
            variants = [best_aig] + [c for c in structs if c is not best_aig]
            for extra in [balance(c) for c in structs]:
                k = fp(extra)
                if k not in seen:
                    seen.add(k)
                    variants.append(extra)
            if len(variants) > 1:
                net, members, _st = timed("choice", build_choice_network, variants)
                if members:
                    alt = timed("choice", TechMapper(map_lib, objective).map, net, name, members=members)
                    if key(alt) < key(nl):
                        nl = alt                       # outputs are those of variants[0] == best_aig
        except ValueError:
            pass                                       # a choice network that cannot be ordered: keep the single-structure result
    from evohdl.eda import native as _native
    _remap_lim = 400000 if _native.available() else 12000       # the Python remap loop was only affordable on small designs
    if remap_iters and before.num_ands() <= _remap_lim:
        # iterative remap (the ABC `map; strash; resyn; map` loop): the mapped netlist re-expressed as an AIG exposes
        # structure the original AIG hid (cell-level XOR/MAJ/AOI sharing); re-optimize it and map again, keep strict wins.
        # Every accepted AIG is re-verified against `before` below, so this stage cannot change function.
        def _remap_chain(nl0, aig0, trace):
            cur_nl, cur_aig, stall = nl0, aig0, 0
            trace.append(round(nl0.area(lib), 3))
            for _ in range(remap_iters):
                cand = timed("remap", lambda: optimize(cur_nl.to_aig(lib).cleanup(), effort=1))
                n2 = timed("remap", techmap, cand, map_lib, objective, name)
                trace.append(round(n2.area(lib), 3))
                if key(n2) < key(cur_nl):
                    cur_nl, cur_aig, stall = n2, cand, 0
                else:
                    stall += 1
                    if stall >= 1:
                        break
            return cur_nl, cur_aig
        nl, best_aig = _remap_chain(nl, best_aig, remap_trace)
        if _nat0.available() and objective == "area":
            # remap is chaotic (a different but equivalent start netlist leads to a different local optimum); the native kernel
            # makes extra chains cheap, so restart from jittered-area mappings of the same structure and keep the best result
            na_r = best_aig.num_ands()
            n_chains = remap_chains if remap_chains is not None else \
                (24 if na_r <= 300 else 16 if na_r <= 1000 else 8 if na_r <= 3000 else 3 if na_r <= 20000 else 0)
            base_aig = best_aig

            def _one_chain(sd):
                n0 = techmap(base_aig, _noisy_lib(map_lib, 1000 + sd, (0.05, 0.15, 0.3)[sd % 3]), objective, name)
                tr: list = []
                n_c, a_c = _remap_chain(n0, base_aig, tr)
                return n_c, a_c, min(tr)

            if jobs > 1 and n_chains > 1:          # independent chains -> fork pool; merged in chain order => same result as jobs=1
                import multiprocessing as mp
                global _PARC
                _PARC = _one_chain
                t_pc = time.time()
                with mp.get_context("fork").Pool(min(jobs, n_chains)) as pool:
                    chain_res = pool.map(_par_chain, range(n_chains))
                stages["remap_chains_parallel"] = time.time() - t_pc
            else:
                chain_res = [_one_chain(sd) for sd in range(n_chains)]
            for sd, (n_c, a_c, mn) in enumerate(chain_res):
                remap_trace.append(("chain", sd, mn))
                if key(n_c) < key(nl):
                    nl, best_aig = n_c, a_c
    if objective == "area" and perturb:
        # mapper multi-start on the final structure (cheap on small/medium designs): jittered-area mappings, keep the best true area
        na_ = best_aig.num_ands()
        if _nat0.available():                  # a jittered mapping costs milliseconds natively: search more, on bigger designs
            n_try = 32 if na_ <= 200 else 16 if na_ <= 1000 else 8 if na_ <= 10000 else 3 if na_ <= 60000 else 0
        else:
            n_try = 24 if na_ <= 200 else 8 if na_ <= 600 else 0
        pool = [best_aig] + ([c for c in structs if c is not best_aig][:3] if best_aig.num_ands() <= 200 else [])
        for ci, cs in enumerate(pool):
            for sd in range(n_try if ci == 0 else n_try // 2):
                n2 = timed("perturb", techmap, cs, _noisy_lib(map_lib, sd, (0.05, 0.15, 0.3)[sd % 3]), objective, name)
                if key(n2) < key(nl):
                    nl, best_aig = n2, cs
    sizing = None
    if objective == "delay":
        # timing-driven sizing on the critical path; with several start structures (ripple ... Kogge-Stone) each is sized and the
        # choice follows the budget: smallest area that meets `target_period`, else the fastest.
        import copy
        cons_d = parse_sdc(sdc_text, nl) if sdc_text else Constraints(period=period, clock_port=nl.clock, wire_model=wire_model)
        pool_d = mapped if before.num_ands() <= 3000 else [(best_aig, nl)]
        sized = []
        for c, n_c in pool_d:
            n_s = copy.deepcopy(n_c)
            info = timed("sizing", size_for_timing, n_s, lib, cons_d, target=target_period)
            sized.append((c, n_s, info))
        ok = [x for x in sized if target_period is not None and x[2]["min_period_after"] <= target_period]
        pick = min(ok, key=lambda x: (x[1].area(lib), x[2]["min_period_after"])) if ok else \
            min(sized, key=lambda x: (round(x[2]["min_period_after"], 4), x[1].area(lib)))
        best_aig, nl, sizing = pick
    opt = best_aig
    v_opt = timed("verify", verify, before, opt, conflict_limit) if opt is not before else CecResult("EQUIVALENT", "identical", "no optimization applied")
    v_map = timed("verify", verify, opt, nl.to_aig(lib), conflict_limit)
    status = "NOT_EQUIVALENT" if "NOT_EQUIVALENT" in (v_opt.status, v_map.status) else \
             "EQUIVALENT" if v_opt.status == v_map.status == "EQUIVALENT" else "SIM_ONLY"
    cons = parse_sdc(sdc_text, nl) if sdc_text else Constraints(period=period, clock_port=nl.clock, wire_model=wire_model)
    extra = {}
    timing = functional = nl
    flop_count = nl.stats(lib)["flops"]
    if power_options is not None:
        from evohdl.eda.power_opt import apply
        nl, lib, timing, functional, stats = timed("power_opt", apply, nl, lib, cons, power_options)
        if any(stats[key] for key in ("clock_gates", "mbff_cells", "vt_swaps")):
            proof = timed("verify", sequential_equiv_matched if before.latches else combinational_equiv,
                          before, functional.to_aig(lib), conflict_limit)
            stats["lec"] = proof.status
            if proof.status != "EQUIVALENT":
                raise ValueError(f"Batch A equivalence proof failed: {proof.status} ({proof.reason})")
            status = proof.status
        else:
            stats["lec"] = status
        extra.update(power_optimization=stats, output_library=lib)
    if retiming:
        if any(latch["init"] != 0 for latch in before.latches):
            extra["retiming"] = {"moves": 0, "status": "nonzero initial-state boundary"}
        else:
            from evohdl.eda.retiming import retime
            candidate, extra["retiming"] = timed("retiming", retime, nl, lib, cons)
            if candidate is not nl:
                nl = timing = functional = candidate
                flop_count = nl.stats(lib)["flops"]
    power_netlist = nl
    if scan_chains:
        from evohdl.eda.dft_scan import insert
        nl, lib, extra["scan"] = timed("scan", insert, nl, lib, scan_chains)
        extra["output_library"] = lib
    parasitics = None
    if floorplan or spef:
        from evohdl.eda.lec import bus_verilog
        from evohdl.eda.native_sta import analyze_native
        from evohdl.eda.phys_aware import timing_inputs
        names = {}
        bus_verilog(nl, lib, net_names=names)
        parasitics, physical = timing_inputs(timing, lib, floorplan, spef, names)
        try:
            result = analyze_native(timing, lib, cons, parasitics=parasitics)
            physical.update(native_wns_ns=result.wns, native_min_period_ns=result.min_period)
        except _native.Unsupported as exc:
            physical.update(native_sta_status=str(exc))
        extra["physical_timing"] = physical
    sta = analyze(timing, lib, cons, parasitics=parasitics)
    pw = estimate_power(functional, lib, cons, physical=power_netlist if power_options is not None else None)
    if power_options is not None:
        # Cycle activity is obtained from the synchronous reduction. Clock-net
        # capacitance and leakage are measured against the physical instances.
        extra["power"] = pw
    return {
        "name": name, "ands_before": before.num_ands(), "ands_after": opt.num_ands(),
        "depth_before": before.depth(), "depth_after": opt.depth(),
        "cells": len(nl.cells), "area": round(nl.area(lib), 3), "flops": flop_count,
        "wns": round(sta.wns, 5), "min_period": round(sta.min_period, 5), "power_uW": round(pw["total_uW"], 4),
        "verify_opt": v_opt.status, "verify_opt_method": v_opt.method,
        "verify_map": v_map.status, "verify_map_method": v_map.method,
        "verified": status,
        "seconds": round(time.time() - t0, 3), "stage_seconds": {k: round(v, 2) for k, v in stages.items()},
        "start_trace": trace, "remap_trace": remap_trace, "winning_start": win_start, "netlist": nl, "sta": sta, "opt_aig": opt, **extra,
    }


def run_flow_rtl(source: str, top: str, lib: Library, **kw) -> dict:   # kw: also jobs=N, fast=True, target_period=ns
    """RTL text -> best netlist: elaborates the default AIG plus its alternative arithmetic/comparator formulations
    (elaborate.elaborate_variants) and runs the multi-start flow over all of them. Same keyword arguments as run_flow."""
    from evohdl.eda.elaborate import elaborate_variants
    vs = elaborate_variants(source, top, speed=kw.get("objective") == "delay")
    kw.setdefault("name", top)
    return run_flow(vs[0], lib, alts=vs[1:], **kw)
