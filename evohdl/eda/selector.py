"""
selector.py -- data-driven pruning of the multi-start flow.

The flow maps many equivalent start structures (heavy/light optimization, raw, XOR-restyled, elaboration variants).
Most of the runtime is spent on starts that almost never win on large designs. `fit()` learns, from logged runs
(scripts/collect_traces.py), the cheapest start subset per design-size bucket whose mean area regret on the training set is
within a tolerance; `skip_labels()` applies the learned table at run time. The model is a small lookup table (a depth-1 decision
tree over log-size), stored in selector_model.json; refit it for a new library/technology with scripts/train_selector.py.
It only drops *start structures*: every result is still verified, and pruning can only cost area, never correctness.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Iterable, List, Optional

MODEL_PATH = Path(__file__).with_name("selector_model.json")

# candidate pruning policies, ordered cheapest-last (fewest starts)
POLICIES: Dict[str, str] = {
    "all": "",
    "no_raw": "raw",
    "no_raw_no_xor_light": "raw|xor_light",
    "heavy_light_only": "raw|xor_|_raw",
    "heavy_only": "raw|xor_|light",
}
BUCKETS = [0, 150, 400, 1000, 10 ** 9]


def _dropped(label: str, policy: str) -> bool:
    toks = POLICIES[policy].split("|") if POLICIES[policy] else []
    for t in toks:
        if (t == "raw" and label.endswith("raw")) or (t == "xor_light" and label == "xor_light") or \
           (t == "xor_" and label.startswith("xor_")) or (t == "_raw" and label.endswith("_raw")) or \
           (t == "light" and label.endswith("light")):
            return True
    return False


def fit(rows: Iterable[dict], tol_pct: float = 0.15, min_n: int = 5) -> dict:
    rows = list(rows)
    model = {"buckets": BUCKETS, "policy": [], "tol_pct": tol_pct, "n_train": len(rows)}
    order = list(POLICIES)
    for lo, hi in zip(BUCKETS, BUCKETS[1:]):
        R = [r for r in rows if lo <= r["raw_ands"] < hi]
        chosen = "all"
        if len(R) < min_n:                          # too little evidence for this bucket: inherit the neighbouring smaller bucket
            model["policy"].append(model["policy"][-1] if model["policy"] else "all")
            continue
        for pol in order[1:]:
            reg = []
            for r in R:
                best = min(s["area"] for s in r["starts"])
                keep = [s["area"] for s in r["starts"] if not _dropped(s["start"], pol)]
                reg.append(100 * (min(keep) / best - 1) if keep else 99.0)
            if R and sum(reg) / len(reg) <= tol_pct:
                chosen = pol                       # later policies are cheaper: keep the cheapest one within tolerance
        model["policy"].append(chosen)
    return model


def load_model() -> dict:
    try:
        return json.loads(MODEL_PATH.read_text())
    except (OSError, ValueError):
        return {"buckets": BUCKETS, "policy": ["all"] * (len(BUCKETS) - 1)}


def skip_labels(raw_ands: int, labels: List[str], model: dict | None = None) -> set:
    model = model or load_model()
    b = model["buckets"]
    for i in range(len(b) - 1):
        if b[i] <= raw_ands < b[i + 1]:
            pol = model["policy"][i]
            return {l for l in labels if _dropped(l, pol)}
    return set()


# ----------------------------------------------------------------------------------------------- tree model
# One small regression tree per pruning policy predicts the area regret (%) of using that policy on a design from cheap structural
# features of its AIG. At run time the cheapest policy whose predicted regret is within tolerance is used. Trees are stored as plain
# arrays (selector_tree.json) and evaluated here without scikit-learn, so inference needs no dependency (and is trivial to port to C++/Rust).
TREE_PATH = Path(__file__).with_name("selector_tree.json")
FEATURES = ["log2_ands", "depth", "depth_per_100_ands", "n_in", "n_variants"]


def features(raw_ands: int, depth: int, n_in: int, n_variants: int) -> List[float]:
    import math
    return [math.log2(max(raw_ands, 1)), float(depth), 100.0 * depth / max(raw_ands, 1), float(n_in), float(n_variants)]


def _tree_predict(tree: dict, x: List[float]) -> float:
    i = 0
    while tree["left"][i] != -1:
        i = tree["left"][i] if x[tree["feature"][i]] <= tree["threshold"][i] else tree["right"][i]
    return tree["value"][i]


def policy_regrets(row: dict) -> Dict[str, float]:
    best = min(s["area"] for s in row["starts"])
    out = {}
    for pol in POLICIES:
        keep = [s["area"] for s in row["starts"] if not _dropped(s["start"], pol)]
        out[pol] = 100 * (min(keep) / best - 1) if keep else 99.0
    return out


def row_features(row: dict) -> List[float]:
    return features(row["raw_ands"], row.get("depth", 0), row.get("n_in", 0), row.get("n_variants", 1))


def fit_trees(rows: Iterable[dict], max_depth: int = 2, min_leaf: int = 8) -> dict:
    from sklearn.tree import DecisionTreeRegressor
    rows = list(rows)
    X = [row_features(r) for r in rows]
    model = {"features": FEATURES, "n_train": len(rows), "trees": {}}
    reg = [policy_regrets(r) for r in rows]
    for pol in list(POLICIES)[1:]:
        t = DecisionTreeRegressor(max_depth=max_depth, min_samples_leaf=min_leaf, random_state=0).fit(X, [r[pol] for r in reg]).tree_
        model["trees"][pol] = {"left": t.children_left.tolist(), "right": t.children_right.tolist(), "feature": t.feature.tolist(),
                               "threshold": t.threshold.tolist(), "value": [float(v[0][0]) for v in t.value]}
    return model


def choose_policy(model: dict, x: List[float], tol_pct: float = 0.05) -> str:
    chosen = "all"
    for pol in list(POLICIES)[1:]:                       # ordered cheapest-last
        if pol in model["trees"] and _tree_predict(model["trees"][pol], x) <= tol_pct:
            chosen = pol
    return chosen


def load_tree_model() -> dict | None:
    try:
        return json.loads(TREE_PATH.read_text())
    except (OSError, ValueError):
        return None


def skip_labels_tree(x: List[float], labels: List[str], tol_pct: float = 0.05) -> set | None:
    m = load_tree_model()
    if m is None:
        return None
    pol = choose_policy(m, x, tol_pct)
    return {l for l in labels if _dropped(l, pol)}
