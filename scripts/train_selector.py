#!/usr/bin/env python3
"""Fit the pruning selectors from collect_traces.py output and write evohdl/eda/selector_model.json (size-bucket lookup, fallback)
and evohdl/eda/selector_tree.json (per-policy regression trees, used by default). usage: train_selector.py traces.jsonl... [--tol 0.15]"""
import argparse, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from evohdl.eda import selector
ap = argparse.ArgumentParser(); ap.add_argument("traces", nargs="+"); ap.add_argument("--tol", type=float, default=0.15); a = ap.parse_args()
rows = [json.loads(l) for f in a.traces for l in open(f)]
rows = [r for r in rows if r.get("starts")]
m = selector.fit(rows, a.tol); selector.MODEL_PATH.write_text(json.dumps(m, indent=1) + "\n"); print("lookup:", json.dumps(m))
t = selector.fit_trees(rows); selector.TREE_PATH.write_text(json.dumps(t) + "\n"); print("trees fitted on", t["n_train"], "designs; features:", t["features"])
