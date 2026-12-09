#!/usr/bin/env python3
"""Wall-clock scaling of `--jobs N` plus a contention check. Run on a MULTI-CORE machine:
    python3 scripts/profile_jobs.py --lib libs/sky130_hd_usable.lib --designs prime_alu32 mul8 --jobs 1 2 4 8
For each (design, N) it reports wall seconds, speedup vs N=1, CPU seconds (user+sys of children) and parallel efficiency
(cpu_time / (wall * N)); results must be bit-identical across N (area, cell count, winning start) or the run is flagged.
It also prints os.cpu_count(): on a 1-core box the table is meaningless and says so."""
import argparse, json, os, resource, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evohdl.eda.elaborate import elaborate_variants
from evohdl.eda.flow import run_flow
from evohdl.eda.liberty import load_liberty

ap = argparse.ArgumentParser(); ap.add_argument("--lib", required=True); ap.add_argument("--designs", nargs="+", required=True)
ap.add_argument("--jobs", nargs="+", type=int, default=[1, 2, 4]); ap.add_argument("--no-prune", action="store_true"); a = ap.parse_args()
lib = load_liberty(a.lib); cores = os.cpu_count()
suite = {b["name"]: b for b in json.loads((ROOT / "benchmarks" / "suite.json").read_text())["benchmarks"]}
print(f"cpu_count={cores}" + ("   WARNING: single core -> speedup numbers are not meaningful" if cores == 1 else ""))
print(f"{'design':<14}{'jobs':>5}{'wall_s':>9}{'speedup':>9}{'cpu_s':>9}{'eff%':>7}  identical")
for n in a.designs:
    b = suite[n]; src = "\n".join((ROOT / f).read_text() for f in b["files"]); vs = elaborate_variants(src, b["top"])
    base = None; ref = None
    for j in a.jobs:
        c0 = resource.getrusage(resource.RUSAGE_CHILDREN); s0 = resource.getrusage(resource.RUSAGE_SELF); t = time.time()
        r = run_flow(vs[0], lib, b["top"], 2, "area", 5.0, alts=vs[1:], jobs=j, prune=not a.no_prune)
        wall = time.time() - t; c1 = resource.getrusage(resource.RUSAGE_CHILDREN); s1 = resource.getrusage(resource.RUSAGE_SELF)
        cpu = (c1.ru_utime + c1.ru_stime - c0.ru_utime - c0.ru_stime) + (s1.ru_utime + s1.ru_stime - s0.ru_utime - s0.ru_stime)
        sig = (r["area"], r["cells"], r["winning_start"]); base = base or wall; ref = ref or sig
        print(f"{n:<14}{j:>5}{wall:>9.1f}{base / wall:>9.2f}{cpu:>9.1f}{100 * cpu / (wall * j):>7.0f}  {'yes' if sig == ref else 'NO <-- nondeterminism'}", flush=True)
