#!/usr/bin/env python3
"""rl_report_run.py -- run the RL PPA agent on one proxy tile and write the numbers the auto-generated report.md quotes.

    python3 scripts/rl_report_run.py --episodes 6 --out build/bench/rl.json

The proxy tile is a seeded irregular tile (default 8k ANDs).  The `cut_dens` state feature is *mapped cells per AND*: a proxy -- there is no placement or routing in this flow.
"""
import argparse, json, os, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(); ap.add_argument("--episodes", type=int, default=6); ap.add_argument("--ands", type=int, default=8000); ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "bench", "rl.json")); a = ap.parse_args(argv)
    from evohdl.eda import native_hier as nh
    from evohdl.eda.liberty import load_liberty
    from evohdl.rl_ppa_agent import PPAEnv, RLAgent
    hl = nh.HierLib(load_liberty(os.path.join(ROOT, "libs", "sky130_hd_usable.lib")))
    params = {"effort": 1, "rounds": 1, "size_iters": 12, "pareto_k": 2, "recovery": 2, "act_words": 4, "max_cuts": 6, "period": 10.0, "freq_mhz": 100.0, "global_size": 1}
    proxy = nh.gen_irregular(a.seed + 77, a.ands, 128, 64); n_and = proxy.info()["ands"]
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    env = PPAEnv(hl, proxy, dict(params), objective="edap", horizon=5, store_path=os.path.join(os.path.dirname(a.out), "rl.evt")); agent = RLAgent(seed=a.seed)
    t0 = time.time(); r = agent.train(env, episodes=a.episodes, verbose=True)
    best = r["best"]; out = {"ands": n_and, "episodes": a.episodes, "passes": r["passes"], "seconds": time.time() - t0, "objective": "EDAP = power * delay^2 * area",
                             "improvement_pct": r["improvement_pct"], "default": r["default"], "best_J": best["J"], "best_knobs": best["knobs"], "best_tag": best["tag"],
                             "congestion_is_proxy": True, "congestion_proxy": "mapped cells per AND of the optimised AIG (3 buckets); no placement / routing exists in this flow"}
    json.dump(out, open(a.out, "w"), indent=1); print(json.dumps(out, indent=1)); return 0


if __name__ == "__main__":
    sys.exit(main())
