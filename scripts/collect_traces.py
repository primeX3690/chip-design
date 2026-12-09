#!/usr/bin/env python3
"""Run the full (unpruned) flow on corpus + benchmark designs and log per-start areas, stage times and remap gains.
This is the training data for evohdl.eda.selector."""
import argparse, json, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evohdl.eda.elaborate import elaborate_variants
from evohdl.eda.flow import run_flow
from evohdl.eda.liberty import load_liberty
ap = argparse.ArgumentParser(); ap.add_argument("--lib", required=True); ap.add_argument("--out", required=True)
ap.add_argument("--corpus", default=str(ROOT / "corpus")); ap.add_argument("--bench", nargs="*", default=[])
ap.add_argument("--shard", default="0/1"); a = ap.parse_args()
lib = load_liberty(a.lib); k, K = (int(x) for x in a.shard.split("/"))
items = []
for f in sorted(Path(a.corpus).glob("*.v")):
    items.append((f.stem, f.read_text(), f.stem.replace("d_", "d", 1)))
suite = {b["name"]: b for b in json.loads((ROOT / "benchmarks" / "suite.json").read_text())["benchmarks"]}
for n in a.bench:
    b = suite[n]; items.append((n, "\n".join((ROOT / x).read_text() for x in b["files"]), b["top"]))
for j, (name, src, top) in enumerate(items):
    if j % K != k:
        continue
    try:
        vs = elaborate_variants(src, top)
        r = run_flow(vs[0], lib, top, 2, "area", 5.0, alts=vs[1:], prune=False, perturb=False)    # unpruned: this is training data
    except Exception as e:                                           # noqa
        print("skip", name, str(e)[:80], flush=True); continue
    row = {"name": name, "raw_ands": vs[0].num_ands(), "depth": vs[0].depth(), "n_in": len(vs[0].inputs), "n_variants": len(vs), "n_out": len(vs[0].outputs),
           "area": r["area"], "seconds": r["seconds"], "stages": r["stage_seconds"], "starts": r["start_trace"],
           "remap": r["remap_trace"], "win": r["winning_start"], "verified": r["verified"]}
    with open(a.out, "a") as fh:
        fh.write(json.dumps(row) + "\n")
    print(name, row["raw_ands"], row["area"], row["seconds"], row["win"], flush=True)
