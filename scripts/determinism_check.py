#!/usr/bin/env python3
"""Bit-identical reproducibility check for the native flow.

Runs the full flow (elaborate -> optimize -> map -> verify) for each design in *fresh interpreter processes* with different
PYTHONHASHSEED values (this randomises str/bytes hashing, set/dict-of-str iteration, and -- through ASLR -- every pointer
address) and different --jobs, then compares a SHA-256 of the canonical mapped netlist (sorted cells + pins), the optimized
AIG arrays, area and cell count. Any mismatch exits non-zero and prints which run differed.

    python scripts/determinism_check.py                       # default: router + 4 small designs, 4 runs each
    python scripts/determinism_check.py --all                 # all 23 suite designs (slow: ~15 min on 1 core)
    python scripts/determinism_check.py epfl_router --runs 6 --jobs 1 2 4
"""
import argparse, hashlib, json, os, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CHILD = r"""
import sys, json, hashlib
sys.path.insert(0, %(root)r)
from evohdl.eda.elaborate import elaborate_variants
from evohdl.eda.flow import run_flow
from evohdl.eda.liberty import load_liberty
lib = load_liberty(%(lib)r)
src = "\n".join(open(f).read() for f in %(files)r)
vs = elaborate_variants(src, %(top)r)
r = run_flow(vs[0], lib, %(top)r, 2, "area", 5.0, alts=vs[1:], jobs=%(jobs)d)
nl = r["netlist"]
canon = sorted((c.type, tuple(sorted(c.pins.items()))) for c in nl.cells)
h_nl = hashlib.sha256(repr(canon).encode()).hexdigest()[:16]
o = r["opt_aig"]
h_aig = hashlib.sha256(repr((o.f0, o.f1, o.outputs)).encode()).hexdigest()[:16]
print("RESULT " + json.dumps({"area": r["area"], "cells": r["cells"], "ands": r["ands_after"], "netlist": h_nl, "aig": h_aig, "verified": r["verified"]}))
"""


def designs(all_):
    suite = {b["name"]: b for b in json.loads((ROOT / "benchmarks" / "suite.json").read_text())["benchmarks"]}
    return suite


def run_one(b, lib, seed, jobs):
    code = CHILD % {"root": str(ROOT), "lib": lib, "files": [str(ROOT / f) for f in b["files"]], "top": b["top"], "jobs": jobs}
    env = dict(os.environ, PYTHONHASHSEED=str(seed))
    t = time.time()
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=3600)
    for line in p.stdout.splitlines():
        if line.startswith("RESULT "):
            return json.loads(line[7:]), time.time() - t
    raise SystemExit("child failed:\n" + p.stderr[-800:])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--runs", type=int, default=4)
    ap.add_argument("--jobs", type=int, nargs="+", default=[1, 2])
    ap.add_argument("--lib", default=str(ROOT / "libs" / "sky130_hd_usable.lib"))
    a = ap.parse_args()
    suite = designs(a.all)
    names = a.names or (list(suite) if a.all else ["epfl_router", "add16", "popcnt16", "fsm_seqdet", "alu_basic"])
    bad = 0
    for n in names:
        b = suite[n]
        res = []
        # full cross product of hash seeds x jobs (never confound the two), `--runs` seeds per jobs value
        for jobs in a.jobs:
            for i in range(a.runs):
                seed = i * 7 + 1
                r, dt = run_one(b, a.lib, seed, jobs)
                res.append((seed, jobs, r, dt))
        keys = {json.dumps({k: v for k, v in r.items()}, sort_keys=True) for _, _, r, _ in res}
        ok = len(keys) == 1
        bad += not ok
        print(f"{'OK  ' if ok else 'DIFF'} {n:<18} runs={len(res)} area={res[0][2]['area']} netlist#={res[0][2]['netlist']} aig#={res[0][2]['aig']}"
              f" verified={res[0][2]['verified']} ({sum(x[3] for x in res):.0f}s)", flush=True)
        if not ok:
            for seed, jobs, r, _ in res:
                print(f"     seed={seed} jobs={jobs} -> {r}")
    print("ALL DETERMINISTIC" if not bad else f"{bad} NON-DETERMINISTIC DESIGN(S)")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
