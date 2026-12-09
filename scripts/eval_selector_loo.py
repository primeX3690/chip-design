#!/usr/bin/env python3
"""Leave-one-out evaluation of the pruning selectors on logged traces (collect_traces.py output).
For every design: fit on all OTHER designs, pick a policy, report the true regret of that choice and the work saved
(sum of AND counts of the start structures kept = proxy for optimize+map time). Compares: no pruning, the size-bucket lookup table,
and the per-policy regression trees. Also prints the optimistic (train==test) number so the generalisation gap is visible."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from evohdl.eda import selector as S
rows = [json.loads(l) for f in sys.argv[1:] for l in open(f)]
rows = [r for r in rows if r.get("starts")]
def cost(r, pol): return sum(s["ands"] for s in r["starts"] if not S._dropped(s["start"], pol))
def run(name, chooser):
    reg, sav, bad = [], [], 0
    for i, r in enumerate(rows):
        pol = chooser(i, r); g = S.policy_regrets(r)[pol]; reg.append(g); sav.append(1 - cost(r, pol) / cost(r, "all")); bad += g > 0.5
    n = len(rows); print(f"{name:<26} mean regret {sum(reg)/n:6.3f}%  worst {max(reg):6.2f}%  designs >0.5% {bad:>3}/{n}  mean work saved {100*sum(sav)/n:5.1f}%")
print(f"{len(rows)} designs ({sum(r['raw_ands']>=1000 for r in rows)} with >=1000 ANDs)")
run("no pruning", lambda i, r: "all")
def lut(i, r):
    m = S.fit([x for j, x in enumerate(rows) if j != i], 0.15); return S.skip_policy(r["raw_ands"], m) if hasattr(S, "skip_policy") else None
def lut_choose(i, r):
    m = S.fit([x for j, x in enumerate(rows) if j != i], 0.15)
    for k in range(len(m["buckets"]) - 1):
        if m["buckets"][k] <= r["raw_ands"] < m["buckets"][k + 1]: return m["policy"][k]
    return "all"
run("size-bucket lookup (LOO)", lut_choose)
def tree_choose(i, r):
    m = S.fit_trees([x for j, x in enumerate(rows) if j != i]); return S.choose_policy(m, S.row_features(r))
run("regression trees (LOO)", tree_choose)
m = S.fit_trees(rows); run("regression trees (train)", lambda i, r: S.choose_policy(m, S.row_features(r)))
