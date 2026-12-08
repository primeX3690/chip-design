#!/usr/bin/env python3
"""Area/delay Pareto curve of the native flow (timing-budget sweep) with the two Yosys/ABC points on the same axes.
Every point is a verified netlist measured with the same STA (Liberty wire-load model). usage:
  pareto_sweep.py --lib libs/sky130_hd_usable.lib --designs add32 mul8 --out pareto.jsonl [--png pareto.png]"""
import argparse, json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
src = (ROOT / "scripts" / "ppa_h2h.py").read_text().replace("\nmain()\n", "\n")
ppa = {"__name__": "ppa", "__file__": str(ROOT / "scripts" / "ppa_h2h.py")}; exec(compile(src, "ppa", "exec"), ppa)
from evohdl.eda.elaborate import elaborate_variants
from evohdl.eda.flow import run_flow
from evohdl.eda.liberty import load_liberty
from evohdl.eda.netlist_read import read_verilog_netlist

ap = argparse.ArgumentParser(); ap.add_argument("--lib", required=True); ap.add_argument("--designs", nargs="+", required=True)
ap.add_argument("--out", required=True); ap.add_argument("--png"); ap.add_argument("--points", type=int, default=7); a = ap.parse_args()
libp = str(Path(a.lib).resolve()); lib = load_liberty(libp)
suite = {b["name"]: b for b in json.loads((ROOT / "benchmarks" / "suite.json").read_text())["benchmarks"]}
res = {}
for n in a.designs:
    b = suite[n]; files = [str(ROOT / f) for f in b["files"]]; text = "\n".join(Path(f).read_text() for f in files)
    pts = []
    for k, sc in (("yosys_area", ppa["AREA_SCRIPT"]), ("yosys_delay", ppa["DELAY_SCRIPT"])):
        txt, _ = ppa["yosys_netlist"](files, b["top"], libp, sc, False)
        if txt:
            m = ppa["measure"](read_verilog_netlist(txt, lib, b["top"]), lib, 5.0); pts.append({"who": k, "area": m["area"], "T": m["min_period"]})
    v0 = elaborate_variants(text, b["top"]); v1 = elaborate_variants(text, b["top"], speed=True)
    ra = run_flow(v0[0], lib, b["top"], 2, "area", 5.0, alts=v0[1:], wire_model="liberty"); rf = run_flow(v1[0], lib, b["top"], 2, "delay", 5.0, alts=v1[1:], wire_model="liberty")
    pts.append({"who": "native_area", "area": ra["area"], "T": ra["min_period"], "verified": ra["verified"]})
    lo, hi = rf["min_period"], max(ra["min_period"], rf["min_period"] * 1.001)
    for i in range(a.points):
        tgt = lo * (hi / lo) ** (i / max(a.points - 1, 1))
        r = run_flow(v1[0], lib, b["top"], 2, "delay", 5.0, alts=v1[1:], target_period=tgt, wire_model="liberty")
        pts.append({"who": "native_budget", "target": round(tgt, 4), "area": r["area"], "T": r["min_period"], "verified": r["verified"]})
    res[n] = pts
    with open(a.out, "a") as f:
        f.write(json.dumps({"design": n, "points": pts}) + "\n")
    print(n, [(p["who"], p["area"], p["T"]) for p in pts], flush=True)
if a.png:
    import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
    fig, axs = plt.subplots(1, len(res), figsize=(5 * len(res), 4), squeeze=False)
    for ax, (n, pts) in zip(axs[0], res.items()):
        for who, mk, c in (("native_budget", "o-", "tab:blue"), ("native_area", "s", "tab:blue"), ("yosys_area", "^", "tab:red"), ("yosys_delay", "v", "tab:red")):
            xs = [p["T"] for p in pts if p["who"] == who]; ys = [p["area"] for p in pts if p["who"] == who]
            ax.plot(xs, ys, mk, color=c, label=who)
        ax.set_title(n); ax.set_xlabel("min period (ns)"); ax.set_ylabel("area (um2)"); ax.legend(fontsize=7); ax.grid(alpha=.3)
    fig.tight_layout(); fig.savefig(a.png, dpi=120)
