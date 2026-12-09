#!/usr/bin/env python3
"""
scale_100m.py -- 100M-gate out-of-core benchmark harness (v12).

    python3 scripts/scale_100m.py --mode a                       # Mode A: hierarchical SoC, ~100M ANDs, one unique pipelined MAC module (dedup + ILM + cut-point LEC)
    python3 scripts/scale_100m.py --mode b --jobs 2              # Mode B: 200 distinct 500k-AND tiles, dedup bypassed, streamed through the disk-backed tile store
    python3 scripts/scale_100m.py --mode b --gates 2000000       # the same flow at a scale that finishes in minutes (4 tiles)
    python3 scripts/scale_100m.py --mode both --tune 10          # tune PPA knobs on a proxy tile first (Bayesian/bandit tuner), then run both modes

What it does
  * Mode A  K instances of one pipelined MAC tile (K = gates / tile ANDs): the tile is synthesised, sized, formally proved and ILM-extracted ONCE.
  * Mode B  T = gates / tile-ands structurally distinct irregular tiles (different seeds -> different structural hashes -> no deduplication); each tile is
            optimised, power-aware mapped, sized, LEC-proved and written to the memory-mapped tile store, then evicted from RAM.
  * both    global STA + boundary sizing over the stitched ILM shells, hierarchical cut-point LEC (per-tile certificates + boundary miter), power report.
  * RSS     the process peak resident set (VmHWM / PeakWorkingSet, Python interpreter and Liberty tables included) is checked against --rss-limit-mb
            (default 1200); the run FAILS (exit 1) when it is exceeded.  A memory governor picks the number of concurrent tiles so that the
            predicted peak stays inside the limit; with the default 500k-AND tiles that means one active tile (the mapper needs ~2 KB / AND).
Honesty notes printed with the table: runtimes of partial runs are PROJECTIONS (measured per-tile time x tiles / jobs) and are labelled as such;
power covers dynamic switching + Liberty leakage only (no clock tree, no internal power); timing is STA over the Liberty NLDM tables with ideal clocks.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

PROFILES = {
    "fast": {"effort": 0, "rounds": 1, "size_iters": 4, "pareto_k": 0, "recovery": 1, "act_words": 2, "max_cuts": 5},
    "balanced": {"effort": 1, "rounds": 1, "size_iters": 12, "pareto_k": 2, "recovery": 2, "act_words": 4, "max_cuts": 6},
    "quality": {"effort": 2, "rounds": 2, "size_iters": 20, "pareto_k": 3, "recovery": 3, "act_words": 8, "max_cuts": 8},
}


def fmt_time(s: float) -> str:
    if s < 120:
        return f"{s:.1f} s"
    if s < 7200:
        return f"{s / 60:.1f} min"
    return f"{s / 3600:.2f} h"


def run_one(hl, args, mode: int, params: dict, store_dir: str) -> dict:
    from evohdl.eda import native_hier as nh
    p = dict(params)
    p.update({"mode": mode, "total_ands": args.gates, "tile_ands": args.tile_ands, "jobs": args.jobs, "mac_w": args.mac_w, "rss_limit_mb": args.rss_limit_mb,
              "seed": args.seed, "lec": 0 if args.no_lec else 1, "max_tiles": args.max_tiles or 0, "ni": args.ni, "nout": args.nout})
    path = os.path.join(store_dir, f"scale_100m_mode_{'ab'[mode]}.evt")
    t0 = time.time()
    r = nh.run_hier(hl, p, path)
    r["wall_s"] = time.time() - t0
    r["store_verified_records"] = nh.verify_store(path)
    if not args.keep_store:
        try:
            os.remove(path)
        except OSError:
            pass
    return r


def project(r: dict, args, mode: int) -> dict:
    """Runtime projection for a partial run (max_tiles / smaller --gates than requested is NOT projected: only max_tiles)."""
    if mode == 1 and args.max_tiles:
        full = math.ceil(args.gates / args.tile_ands)
        if args.max_tiles < full:
            per = r["seconds_tiles"] / max(r["tiles_run"], 1)
            return {"tiles_run": r["tiles_run"], "tiles_full": full, "projected_s": per * full / max(r["jobs_used"], 1)}
    return {}


def print_table(rows, limit_mb: float, proj: dict):
    cols = ["Mode", "AND nodes", "Mapped cells", "Area (um^2)", "WNS (ns)", "Fmax (MHz)", "Power (mW)", "Peak RSS (MB)", "Runtime", "ILM red.", "Cut-point LEC"]
    out = []
    for name, r in rows:
        lec = "EQUIVALENT" if (r["tile_lec_all"] and r["miter_verdict"] == 1) else ("NOT RUN" if r["miter_verdict"] == 2 else "FAILED")
        rss = f"{r['peak_rss_mb']:.0f} {'OK' if r['peak_rss_mb'] < limit_mb else 'OVER'}"
        runtime = fmt_time(r["seconds"]) + (" (partial)" if name in proj else "")
        out.append([name, f"{r['and_nodes']:,.0f}", f"{r['mapped_cells']:,.0f}", f"{r['area_um2']:,.0f}", f"{r['global_wns_ns']:+.3f}", f"{r['max_freq_mhz']:.1f}",
                    f"{r['power_mw']:.2f}", rss, runtime, f"{r['ilm_reduction_pct']:.1f}%", lec])
    w = [max(len(c), *(len(o[i]) for o in out)) for i, c in enumerate(cols)]
    line = "+-" + "-+-".join("-" * x for x in w) + "-+"
    print(line); print("| " + " | ".join(c.ljust(w[i]) for i, c in enumerate(cols)) + " |"); print(line)
    for o in out:
        print("| " + " | ".join(o[i].ljust(w[i]) for i in range(len(cols))) + " |")
    print(line)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["a", "b", "both"], default="both")
    ap.add_argument("--gates", type=float, default=1e8, help="total AND nodes of the design (default 1e8)")
    ap.add_argument("--tile-ands", type=int, default=0, help="Mode B tile size, <= 500k; default = adaptive: 500k for --jobs 1, otherwise sized so the predicted peak RSS stays under --rss-limit-mb (150k-200k for 2-3 jobs on an 8 GB host)")
    ap.add_argument("--mac-w", type=int, default=16, help="Mode A tile = pipelined MAC<w> (default 16)")
    ap.add_argument("--ni", type=int, default=128); ap.add_argument("--nout", type=int, default=64)
    ap.add_argument("--jobs", type=int, default=1, help="concurrent tiles (the memory governor may lower it)")
    ap.add_argument("--rss-limit-mb", type=float, default=1200.0)
    ap.add_argument("--lib", default=os.path.join(ROOT, "libs", "sky130_hd_usable.lib"))
    ap.add_argument("--profile", choices=list(PROFILES), default="balanced")
    ap.add_argument("--period", type=float, default=10.0, help="clock period for STA / sizing (ns)")
    ap.add_argument("--target-delay", type=float, default=0.0, help="sizing + mapping delay target (ns); 0 = use --period")
    ap.add_argument("--freq-mhz", type=float, default=0.0, help="clock for dynamic power (default 1000/period)")
    ap.add_argument("--vdd", type=float, default=1.8)
    ap.add_argument("--act-beta", type=float, default=0.2, help="input toggle probability for the activity simulation")
    ap.add_argument("--w-power", type=float, default=None, help="mapper area<->power exchange rate (um^2 per uW); 0 disables power-aware mapping")
    ap.add_argument("--sz-w-power", type=float, default=None, help="sizer power weight; 0 disables power-aware sizing")
    ap.add_argument("--tune", type=int, default=0, help="Bayesian/bandit PPA tuning trials on a proxy tile before the run (0 = off)")
    ap.add_argument("--rl", type=int, default=0, help="RL PPA agent episodes on a proxy tile before the run (evohdl/rl_ppa_agent.py; minimises EDAP); 0 = off")
    ap.add_argument("--objective", choices=["pdp", "edp", "pdap"], default="edp")
    ap.add_argument("--no-lec", action="store_true"); ap.add_argument("--no-global-size", action="store_true")
    ap.add_argument("--max-tiles", type=int, default=0, help="Mode B: run only the first N tiles (runtime is then projected)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--store-dir", default=None); ap.add_argument("--keep-store", action="store_true")
    ap.add_argument("--json", default=None, help="write the full result record here")
    args = ap.parse_args(argv)

    from evohdl.eda import native_hier as nh
    from evohdl.eda.liberty import load_liberty
    if not nh.available():
        print("scale_100m: the native C++ kernel (v12) is not available - build it with `sh native/build.sh` (EVOHDL_NATIVE=0 disables it)", file=sys.stderr)
        return 2
    if args.tile_ands <= 0:
        args.tile_ands = nh.adaptive_tile_ands(args.jobs, args.rss_limit_mb)
        print(f"scale_100m: adaptive tile size {args.tile_ands:,} ANDs for jobs={args.jobs}, rss limit {args.rss_limit_mb:.0f} MB, host RAM {nh.host_ram_mb() / 1024:.1f} GB", flush=True)
    if args.tile_ands > 500_000:
        print("scale_100m: --tile-ands is capped at 500000", file=sys.stderr); args.tile_ands = 500_000
    store_dir = args.store_dir or os.path.join(ROOT, "build", "scale_100m"); os.makedirs(store_dir, exist_ok=True)
    t_start = time.time()
    lib = load_liberty(args.lib); hl = nh.HierLib(lib)
    params = dict(PROFILES[args.profile])
    params.update({"period": args.period, "vdd": args.vdd, "freq_mhz": args.freq_mhz or 1000.0 / args.period, "act_beta": args.act_beta, "global_size": 0 if args.no_global_size else 1})
    if args.target_delay > 0:
        params.update({"size_target": args.target_delay, "map_target": args.target_delay})
    if args.w_power is not None:
        params["w_power"] = args.w_power
    if args.sz_w_power is not None:
        params["sz_w_power"] = args.sz_w_power
    print(f"scale_100m: {nh.simd_enabled() and 'AVX2' or 'scalar'} kernels, profile={args.profile}, rss limit {args.rss_limit_mb:.0f} MB, jobs={args.jobs}", flush=True)

    if args.tune > 0:
        from evohdl import ai_tuner
        proxy = nh.gen_irregular(args.seed + 99, min(args.tile_ands, 20_000), args.ni, args.nout)
        print(f"tuning on a {proxy.info()['ands']:,}-AND proxy tile, {args.tune} trials, objective {args.objective} ...", flush=True)
        params, hist, _ = ai_tuner.tune_tile(hl, proxy, params, trials=args.tune, objective=args.objective, store_path=os.path.join(store_dir, "tune.evt"), seed=args.seed,
                                             target=None, verbose=True)
        b = min(hist, key=lambda h: h["cost"]); base = hist[0]
        print(f"  best cost {b['cost']:.4g} vs first trial {base['cost']:.4g} ({100 * (1 - b['cost'] / base['cost']):+.1f}%)", flush=True)
        for k in ("lec", "global_size"):
            params.pop(k, None)
        params["global_size"] = 0 if args.no_global_size else 1
        proxy = None

    if args.rl > 0:
        from evohdl.rl_ppa_agent import PPAEnv, RLAgent
        proxy = nh.gen_irregular(args.seed + 77, min(args.tile_ands, 8_000), args.ni, args.nout)
        print(f"RL agent on a {proxy.info()['ands']:,}-AND proxy tile, {args.rl} episodes (objective EDAP) ...", flush=True)
        env = PPAEnv(hl, proxy, dict(params), objective="edap", horizon=5, store_path=os.path.join(store_dir, "rl.evt")); agent = RLAgent(seed=args.seed)
        rr = agent.train(env, episodes=args.rl, verbose=True)
        print(f"  best EDAP {rr['improvement_pct']:+.1f}% vs the default single pass ({rr['passes']} passes)", flush=True)
        keep = {k: params[k] for k in ("global_size",) if k in params}
        params = agent.params_for(params, env.base["period_ns"]); params["period"] = args.period; params["size_target"] = 0.0; params["map_target"] = 0.0; params["unc"] = 0.0; params.update(keep)
        proxy = None

    rows, proj, records = [], {}, {}
    for m, name in ((0, "A: hierarchical SoC"), (1, "B: 200x500k irregular" if args.gates == 1e8 and args.tile_ands == 500_000 else f"B: {math.ceil(args.gates / args.tile_ands)}x{args.tile_ands // 1000}k irregular")):
        if args.mode == "a" and m == 1 or args.mode == "b" and m == 0:
            continue
        print(f"\n== Mode {name} ==", flush=True)
        r = run_one(hl, args, m, params, store_dir)
        print(f"   {r['note']}", flush=True)
        print(f"   tiles synthesised: {r['tiles_run']}  unique modules: {r['unique_modules']}  instances: {r['instances']:,}  jobs used: {r['jobs_used']}  certificate cache: {r['cert_hits']} hit / {r['cert_misses']} proved", flush=True)
        print(f"   global STA walked {r['boundary_cells_walked']:,} boundary cells ({r['global_sta_runs']} shell runs); boundary sizing changed {r['dirty_cells']} cells in {r['dirty_modules']} module(s); WNS {r['global_wns_before_sizing_ns']:+.3f} -> {r['global_wns_ns']:+.3f} ns", flush=True)
        print(f"   hierarchical LEC: tile certificates {'all EQUIVALENT' if r['tile_lec_all'] else 'NOT all equivalent'}; boundary miter: {r['miter_detail']}", flush=True)
        print(f"   tile store: {r['store_mb']:.0f} MB on disk, {r['evictions']} page evictions, {r['store_verified_records']} records re-verified (SHA-256); stages(s): " + ", ".join(f"{k} {v:.1f}" for k, v in r["stage_s"].items()), flush=True)
        rows.append((name, r)); records[name] = r
        pj = project(r, args, m)
        if pj:
            proj[name] = pj
    print()
    print_table(rows, args.rss_limit_mb, proj)
    for name, pj in proj.items():
        print(f"projection ({name}): {pj['tiles_run']} of {pj['tiles_full']} tiles were run; the full {pj['tiles_full']}-tile run would take about {fmt_time(pj['projected_s'])} at this speed (NOT measured).")
    over = [n for n, r in rows if r["peak_rss_mb"] >= args.rss_limit_mb]
    print(f"\nPower = dynamic switching (0.5*alpha*C*V^2*f, alpha from random simulation, beta={args.act_beta}) + Liberty leakage; clock tree / internal power not modelled. "
          f"Timing = Liberty NLDM STA, ideal clock, period {args.period} ns.")
    print(f"peak RSS {'EXCEEDS' if over else 'is inside'} the {args.rss_limit_mb:.0f} MB limit; total wall time {fmt_time(time.time() - t_start)}")
    if args.json:
        with open(args.json, "w") as f:
            json.dump({"args": vars(args), "params": params, "results": records, "projection": proj}, f, indent=1)
    return 1 if over or any(not (r["tile_lec_all"] and r["miter_verdict"] == 1) for _, r in rows if not args.no_lec) else 0


if __name__ == "__main__":
    sys.exit(main())
