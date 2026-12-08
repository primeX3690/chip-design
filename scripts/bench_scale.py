#!/usr/bin/env python3
"""
One command to measure the partitioned C++ flow on a large design: --jobs 1 vs --jobs N, peak RAM, LEC.

    python scripts/bench_scale.py                              # 1,000,000-AND array multiplier, jobs 1 and 4, 60k-AND blocks
    python scripts/bench_scale.py --kind mac_farm --ands 1000000 --jobs 1 4 8
    python scripts/bench_scale.py --ands 200000 --verify both  # small run incl. global SAT-sweeping LEC of the stitched netlist

Each configuration runs in a FRESH process, so `peak RSS` is that run's own high-water mark (parent + fork-pool workers).
Prints one table and writes benchmarks/scale_results.json. Exit code != 0 if any LEC is not EQUIVALENT or results differ across jobs.

verify:  cutpoint (default) = every unique block SAT-proven + FORMAL hierarchical cut-point proof of the stitched netlist (no simulation);
         blocks = every unique block proven equivalent (SAT) + random-simulation check of the complete stitched netlist;
         both = additionally the global SAT-sweeping miter (memory/time heavy; fine up to ~100k ANDs, not for 1M);  none.
"""
import argparse, json, os, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CHILD = r"""
import sys, json, time, hashlib, resource
sys.path.insert(0, %(root)r)
from evohdl.eda.gen_designs import target_ands
from evohdl.eda.liberty import load_liberty
from evohdl.eda.scale import run_scale_flow
lib = load_liberty(%(lib)r)
t = time.time(); f, desc = target_ands(%(kind)r, %(ands)d); g = f(); tgen = time.time() - t
r = run_scale_flow(g, lib, "bench", max_block_ands=%(block)d, effort=%(effort)d, jobs=%(jobs)d, verify=%(verify)r, hier=True, dedup=True)
nl = r.pop("netlist")
sig = hashlib.sha256(repr(sorted((c.type, tuple(sorted(c.pins.items()))) for c in nl.cells)).encode()).hexdigest()[:16]
r["netlist_hash"] = sig; r["design"] = desc; r["gen_seconds"] = round(tgen, 1)
r["bytes_per_node"] = float(r["bytes_per_node"])
print("RESULT " + json.dumps(r, default=float))
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kind", default="multiplier", choices=["multiplier", "mac_farm", "adder_tree"])
    ap.add_argument("--ands", type=int, default=1_000_000)
    ap.add_argument("--jobs", type=int, nargs="+", default=[1, 4])
    ap.add_argument("--block", type=int, default=60000, help="max AND nodes per block (bounds peak RAM)")
    ap.add_argument("--effort", type=int, default=1)
    ap.add_argument("--verify", default="cutpoint", choices=["cutpoint", "blocks", "both", "none"])
    ap.add_argument("--lib", default=str(ROOT / "libs" / "sky130_hd_usable.lib"))
    a = ap.parse_args()
    rows = []
    for j in a.jobs:
        code = CHILD % {"root": str(ROOT), "lib": a.lib, "kind": a.kind, "ands": a.ands, "block": a.block, "effort": a.effort, "jobs": j, "verify": a.verify}
        t = time.time()
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        res = next((json.loads(l[7:]) for l in p.stdout.splitlines() if l.startswith("RESULT ")), None)
        if res is None:
            sys.exit(f"jobs={j} failed:\n{p.stderr[-1500:]}")
        res["wall_seconds"] = round(time.time() - t, 1)
        rows.append(res)
    r0 = rows[0]
    print(f"\ndesign: {r0['design']}  ({r0['ands']:,} AND nodes)  block<={a.block:,}  verify={a.verify}")
    print(f"packed AIG: {r0['bytes_per_node']:.1f} B/node; blocks {r0['blocks']} ({r0['unique_blocks']} unique after dedup); cut nets {r0['cut_nets']:,}")
    print(f"{'jobs':>4} {'flow s':>8} {'speedup':>8} {'peak RSS MB':>12} {'cells':>9} {'area':>12} {'block LEC':>11} {'stitch sim':>11} {'global LEC':>11}  netlist")
    for r in rows:
        print(f"{r['jobs']:>4} {r['seconds']:>8.1f} {rows[0]['seconds'] / r['seconds']:>7.2f}x {r['peak_rss_mb']:>12.0f} {r['cells']:>9,} {r['area']:>12.0f} "
              f"{r['block_lec']:>11} {str(r['stitch_sim']):>11} {str(r['global_lec']):>11}  {r['netlist_hash']}")
    print("stage seconds (jobs=%d): %s" % (rows[0]["jobs"], rows[0]["stage_seconds"]))
    same = len({r["netlist_hash"] for r in rows}) == 1
    ok = all(r["block_lec"] == "EQUIVALENT" and r["stitch_sim"] in (None, "SIM_ONLY", "FORMAL_EQUIVALENT") and r["global_lec"] in (None, "EQUIVALENT") for r in rows)
    print("jobs-independent (bit-identical netlist):", "YES" if same else "NO", "| LEC:", "PASS" if ok else "FAIL")
    out = ROOT / "benchmarks" / "scale_results.json"
    out.write_text(json.dumps(rows, indent=1))
    sys.exit(0 if same and ok else 1)


if __name__ == "__main__":
    main()
