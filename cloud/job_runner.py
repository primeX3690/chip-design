"""One job, one process:  python -m cloud.job_runner <job_dir>   (job.json in, artifacts + result.json out).  Spawned and reaped by cloud.service.JobManager so that
CPU seconds and peak RAM are measured by the kernel for exactly this job.

Job types
  rtl         Verilog (+ optional .lib text)  -> evohdl.eda flow (multi-start synthesis, techmap, sizing, flat SAT-sweep CEC of the netlist against the RTL AIG)
  yosys_json  Yosys JSON hierarchy            -> evohdl.yosys_hier hierarchical flow (dedup, per-module LEC, cut-point LEC certificate, ILM)
  bench       synthetic hierarchical SoC      -> distributed master/worker cluster (C++ tile flow, ILM global STA, hierarchical cut-point LEC); `gates` AND nodes
Targets: Area | Balanced | Delay | Low-Power | RL-Auto.  RTL jobs: Area/Balanced/Delay map to the flow's area / timing-aware / delay objectives; the Python flow has no
power-driven mapper, so Low-Power = minimum-area netlist with the estimated power reported (power tracks switched capacitance); RL-Auto = a bandit over those four
presets that keeps the best EDAP.  Bench jobs run the native power-aware flow with per-target knobs; RL-Auto there runs the RL agent (evohdl.rl_ppa_agent) on a proxy tile.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

DEFAULT_LIB = os.path.join(ROOT, "libs", "sky130_hd_usable.lib")


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class Job:
    def __init__(self, d: str):
        self.d = d; self.spec = json.load(open(os.path.join(d, "job.json")))

    def progress(self, **p):
        tmp = os.path.join(self.d, "progress.json.tmp")
        with open(tmp, "w") as f:
            json.dump({**p, "ts": time.time()}, f)
        os.replace(tmp, os.path.join(self.d, "progress.json"))

    def lib(self):
        from evohdl.eda.liberty import load_liberty
        text = self.spec.get("lib")
        if text:
            p = os.path.join(self.d, "uploaded.lib"); open(p, "w").write(text); return load_liberty(p), p
        return load_liberty(DEFAULT_LIB), DEFAULT_LIB

    def write(self, name: str, data):
        mode = "wb" if isinstance(data, bytes) else "w"
        with open(os.path.join(self.d, name), mode) as f:
            f.write(data)


def _lib_sha(lib_path: str) -> str:
    return sha(open(lib_path, "rb").read())


def _edap(power_mw: float, period: float, area: float) -> float:
    return max(power_mw, 1e-12) * period * period * max(area, 1e-9) * 1e-3


# ------------------------------------------------------------------------------------------------------------ rtl
RTL_PRESETS = {"Area": dict(objective="area", effort=2), "Balanced": dict(objective="area", effort=1, timing=True), "Delay": dict(objective="delay", effort=2),
               "Low-Power": dict(objective="area", effort=2)}


def run_rtl(job: Job) -> dict:
    from evohdl.eda.flow import run_flow_rtl
    from evohdl.eda.sta import Constraints, analyze, estimate_power
    spec = job.spec; lib, lib_path = job.lib(); period = float(spec.get("period", 5.0)); src = spec["verilog"]; top = spec["top"]
    names = list(RTL_PRESETS) if spec["target"] == "RL-Auto" else [spec["target"]]
    arms, best = [], None
    for i, nm in enumerate(names):
        job.progress(phase="synthesis", done=i, total=len(names), tile=nm if len(names) > 1 else "flow")
        pr = RTL_PRESETS[nm]
        kw = dict(effort=pr["effort"], objective=pr["objective"], period=period, fast=(spec["target"] == "RL-Auto"))
        if pr.get("timing"):
            kw["target_period"] = period
        r = run_flow_rtl(src, top, lib, **kw)
        nl = r["netlist"]; pw = estimate_power(nl, lib, Constraints(period=period, clock_port=nl.clock))
        power_mw = (pw.get("total_uW", r["power_uW"])) * 1e-3 if isinstance(pw, dict) else r["power_uW"] * 1e-3
        arm = {"preset": nm, "area_um2": r["area"], "min_period_ns": r["min_period"], "power_mw": power_mw, "cells": r["cells"], "verified": r["verified"], "edap": _edap(power_mw, r["min_period"], r["area"]), "seconds": r["seconds"]}
        arms.append(arm)
        if best is None or (r["verified"] == "EQUIVALENT" and (best[1]["verified"] != "EQUIVALENT" or arm["edap"] < best[1]["edap"])):
            best = (r, arm, nm)
    r, arm, nm = best
    verilog = r["netlist"].to_verilog(lib)
    job.write("output_evohdl.v", verilog)
    summary = {"preset": nm, "area_um2": r["area"], "cells": r["cells"], "flops": r["flops"], "min_period_ns": r["min_period"], "fmax_mhz": 1000.0 / r["min_period"], "wns_ns": r["wns"],
               "power_mw": arm["power_mw"], "ands_before": r["ands_before"], "ands_after": r["ands_after"], "depth": r["depth_after"], "edap": arm["edap"], "equivalence": r["verified"]}
    job.write("ppa_report.json", json.dumps({"summary": summary, "arms": arms, "stage_seconds": r["stage_seconds"], "winning_start": r["winning_start"], "period_ns": period,
                                             "note": "STA: Liberty NLDM, ideal clock, flat wire model; power: random-simulation switching + leakage (not signoff)"}, indent=1, default=str))
    cert = {"kind": "flat SAT-sweep CEC (RTL AIG vs mapped netlist); design is small enough that no cut points are needed", "verdict": r["verified"], "method_netlist": r["verify_map_method"],
            "method_optimisation": r["verify_opt_method"], "source_sha256": sha(src.encode()), "netlist_sha256": sha(verilog.encode()), "library_sha256": _lib_sha(lib_path), "tool": "evohdl-cloud-v13"}
    job.write("lec_certificate.json", json.dumps(cert, indent=1))
    return {"gates": float(r["ands_before"]), "lec_status": r["verified"], "cluster_peak_ram_mb": 0.0}


# ------------------------------------------------------------------------------------------------------------ yosys json
def run_yosys_json(job: Job) -> dict:
    from evohdl import yosys_hier as yh
    from evohdl.eda.sta import Constraints, analyze, estimate_power
    spec = job.spec; lib, lib_path = job.lib(); period = float(spec.get("period", 10.0))
    d = yh.load_yosys_json(spec["yosys_json"] if isinstance(spec["yosys_json"], (dict, str)) else json.dumps(spec["yosys_json"]))
    job.progress(phase="synthesis", done=0, total=1, tile=spec["top"])
    res = yh.synthesize_hierarchy(d, lib, spec["top"], jobs=1, effort=1 if spec["target"] != "Area" else 2)
    nl = res["netlist"]; verilog = nl.to_verilog(lib)
    sta = analyze(nl, lib, Constraints(period=period, clock_port=nl.clock)); pw = estimate_power(nl, lib, Constraints(period=period, clock_port=nl.clock))
    cert = res["certificate"]; power_mw = (pw.get("total_uW", 0.0) if isinstance(pw, dict) else 0.0) * 1e-3
    area = nl.area(lib); minp = period - sta.wns
    job.write("output_evohdl.v", verilog)
    summary = {"area_um2": area, "cells": len(nl.cells), "min_period_ns": minp, "fmax_mhz": 1000.0 / max(minp, 1e-9), "wns_ns": sta.wns, "power_mw": power_mw, "ands": cert["ands"],
               "edap": _edap(power_mw, minp, area), "equivalence": cert["cutpoint_lec"], "module_instances": res["dedup"]["module_instances"], "unique_modules": res["dedup"]["unique_modules"]}
    job.write("ppa_report.json", json.dumps({"summary": summary, "dedup": res["dedup"], "ilm": res["ilm"], "modules": res["modules"], "period_ns": period}, indent=1, default=str))
    cert = dict(cert); cert.update({"netlist_sha256": sha(verilog.encode()), "library_sha256": _lib_sha(lib_path), "tool": "evohdl-cloud-v13"})
    job.write("lec_certificate.json", json.dumps(cert, indent=1, default=str))
    return {"gates": float(cert["ands"]), "lec_status": cert["cutpoint_lec"], "cluster_peak_ram_mb": 0.0}


# ------------------------------------------------------------------------------------------------------------ bench (distributed cluster)
BENCH_PRESETS = {"Area": {"w_power": 1.0, "sz_w_power": 0.5, "delay_slack": 0.25, "max_cuts": 4, "pareto_k": 0, "size_iters": 8},
                 "Balanced": {},
                 "Delay": {"w_power": 0.5, "sz_w_power": 0.2, "delay_slack": 0.0, "cut_w_delay": 1.0, "max_cuts": 6, "lr_W": 400.0, "lr_eta": 10.0},
                 "Low-Power": {"w_power": 30.0, "sz_w_power": 3.0, "delay_slack": 0.15}}


def default_design(gates: float, tile_ands: int, name: str) -> dict:
    share = gates / 4.0
    return {"name": name, "partitions": [
        {"name": "mac8", "kind": "mac", "w": 8, "rows_per_stage": 3, "target_ands": share},
        {"name": "mac16", "kind": "mac", "w": 16, "rows_per_stage": 4, "target_ands": share},
        {"name": "ctrlA", "kind": "irregular", "ands": tile_ands, "seed": 3, "ni": 128, "nout": 64, "target_ands": share},
        {"name": "ctrlB", "kind": "irregular", "ands": tile_ands, "seed": 4, "ni": 128, "nout": 64, "target_ands": share}]}


def run_bench(job: Job) -> dict:
    from distributed.master import run_cluster
    from evohdl.eda import native_hier as nh
    if not nh.available():
        raise RuntimeError("bench jobs need the native C++ kernel")
    spec = job.spec; lib, lib_path = job.lib(); gates = float(spec["gates"]); period = float(spec.get("period", 8.0))
    workers = max(1, min(int(spec.get("workers", 2)), 16)); tile_ands = int(spec.get("tile_ands", 20000))
    design = spec.get("design") or default_design(gates, tile_ands, spec.get("name", "bench"))
    params = {"period": period, "freq_mhz": 1000.0 / period, **BENCH_PRESETS.get(spec["target"], {})}
    rl = None
    if spec["target"] == "RL-Auto":
        from evohdl.rl_ppa_agent import PPAEnv, RLAgent
        job.progress(phase="rl-tuning", done=0, total=1)
        hl = nh.HierLib(lib); proxy = nh.gen_irregular(11, 4000, 64, 32)
        env = PPAEnv(hl, proxy, {"period": period}, objective="edap", horizon=4); agent = RLAgent(seed=1)
        rl = agent.train(env, episodes=3)
        params = agent.params_for({**params, "freq_mhz": 1000.0 / period}, env.base["period_ns"]); params["period"] = period; params["size_target"] = 0; params["map_target"] = 0
        params["unc"] = 0.0
        del hl
    store = os.path.join(job.d, "tiles.evt")
    res = run_cluster(design, store, workers=workers, params=params, lib_path=lib_path, progress=lambda e: job.progress(**e))
    g, t, cl = res["global"], res["totals"], res["cluster"]
    summary = {"and_nodes": t["and_nodes"], "mapped_cells": t["mapped_cells"], "area_um2": t["area_um2"], "power_mw": t["power_mw"], "global_wns_ns": g["global_wns_ns"], "min_period_ns": g["min_period_ns"],
               "fmax_mhz": g["max_freq_mhz"], "edap": _edap(t["power_mw"], max(g["min_period_ns"], 1e-9), t["area_um2"]), "ilm_reduction_pct": t["ilm_reduction_pct"], "instances": g["instances"],
               "unique_modules": g["unique_modules"], "master_peak_rss_mb": cl["master_peak_rss_mb"], "equivalence": res["lec"]["status"]}
    job.write("ppa_report.json", json.dumps({"summary": summary, "partitions": res["partitions"], "global": g, "cluster": cl, "rl": rl, "params": params,
                                             "note": "model outputs: Liberty NLDM STA with ideal clocks, switching + leakage power; not signoff"}, indent=1, default=str))
    job.write("lec_certificate.json", json.dumps({"kind": "hierarchical cut-point LEC: per-tile SAT-sweep certificates + boundary miter", **res["lec"], "library_sha256": _lib_sha(lib_path), "tool": "evohdl-cloud-v13"}, indent=1, default=str))
    lines = [f"// EvoHDL bench job '{design['name']}' -- hierarchical SoC; gate-level tile netlists live in the tile store ({os.path.basename(store)}), this file is the top-level manifest.",
             f"// {t['and_nodes']:,.0f} AND nodes, {g['instances']:,} instances of {g['unique_modules']} unique modules, LEC {res['lec']['status']}"]
    lines += [f"//   {p['name']}: {p['instances']:,} x module {p['module_id']} ({p['tile_ands']:,} ANDs, {p['tile_cells']:,} cells)" for p in res["partitions"]]
    lines += [f"module {design['name']}_top(); endmodule"]
    job.write("output_evohdl.v", "\n".join(lines) + "\n")
    try:
        os.remove(store)
    except OSError:
        pass
    peak = cl["master_peak_rss_mb"] + sum(cl["worker_peak_rss_mb"].values())
    return {"gates": float(t["and_nodes"]), "lec_status": res["lec"]["status"], "cluster_peak_ram_mb": peak}


def main(argv=None) -> int:
    d = (argv or sys.argv[1:])[0]
    job = Job(d)
    try:
        job.progress(phase="start", done=0, total=1)
        out = {"rtl": run_rtl, "yosys_json": run_yosys_json, "bench": run_bench}[job.spec["type"]](job)
        job.write("result.json", json.dumps(out))
        return 0
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"ERROR: {type(e).__name__}: {e}", flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
