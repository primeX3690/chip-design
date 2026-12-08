#!/usr/bin/env python3
"""Fast native-only area check against the stored Yosys numbers in benchmarks/reports/h2h_sky130.jsonl."""
import json, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evohdl.eda.elaborate import elaborate
from evohdl.eda.flow import run_flow, run_flow_rtl
from evohdl.eda.liberty import load_liberty

def main():
    names = sys.argv[1:]
    lib = load_liberty(ROOT / "libs" / "sky130_hd_usable.lib")
    suite = {b["name"]: b for b in json.loads((ROOT / "benchmarks/suite.json").read_text())["benchmarks"]}
    ref = {}
    for l in open(ROOT / "benchmarks/reports/h2h_sky130.jsonl"):
        r = json.loads(l); ref[r["name"]] = r
    tot = []
    for n in names or list(ref):
        b = suite[n]
        src = "\n".join((ROOT / f).read_text() for f in b["files"])
        t = time.time()
        r = run_flow_rtl(src, b["top"], lib, effort=2, objective="area", period=5.0)
        y = ref[n]; best = min(v for v in (y.get("yosys_default"), y.get("yosys_area_strong")) if v)
        print(f"{n:15} native {r['area']:9.1f}  yosys {best:9.1f}  {100*(r['area']/best-1):+6.1f}%  cells {r['cells']:5d}  {r['verified']:11} {time.time()-t:5.1f}s", flush=True)
        tot.append(r['area'] / best)
    import math
    print("geomean native/yosys:", round(math.exp(sum(map(math.log, tot)) / len(tot)), 3))
main()
