#!/usr/bin/env python3
"""Held-out evaluation of learned pruning: run each design with prune=False and prune=True, log area and wall time."""
import argparse, json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evohdl.eda.elaborate import elaborate_variants
from evohdl.eda.flow import run_flow
from evohdl.eda.liberty import load_liberty
ap = argparse.ArgumentParser(); ap.add_argument("--lib", required=True); ap.add_argument("--corpus", required=True)
ap.add_argument("--out", required=True); ap.add_argument("--bench", nargs="*", default=[]); a = ap.parse_args()
lib = load_liberty(a.lib); items = []
for f in sorted(Path(a.corpus).glob("*.v")):
    items.append((f.stem, f.read_text(), f.stem.replace("d_", "d", 1)))
suite = {b["name"]: b for b in json.loads((ROOT / "benchmarks" / "suite.json").read_text())["benchmarks"]}
for n in a.bench:
    b = suite[n]; items.append((n, "\n".join((ROOT / x).read_text() for x in b["files"]), b["top"]))
for name, src, top in items:
    try:
        vs = elaborate_variants(src, top); row = {"name": name, "raw_ands": vs[0].num_ands()}
        for k, pr in (("full", False), ("pruned", True)):
            r = run_flow(vs[0], lib, top, 2, "area", 5.0, alts=vs[1:], prune=pr)
            row[k] = {"area": r["area"], "s": r["seconds"], "verified": r["verified"]}
    except Exception as e:                                         # noqa
        print("skip", name, str(e)[:80], flush=True); continue
    open(a.out, "a").write(json.dumps(row) + "\n"); print(name, row["raw_ands"], row["full"]["area"], row["pruned"]["area"], row["full"]["s"], row["pruned"]["s"], flush=True)
