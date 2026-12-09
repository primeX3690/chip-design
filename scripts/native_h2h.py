#!/usr/bin/env python3
"""Native-kernel (C++) head-to-head against the RECORDED Yosys+ABC areas in benchmarks/reports/h2h_sky130_v7.jsonl (and
scale_sky130.jsonl). No Yosys is needed: the Yosys numbers were measured earlier on the identical library
(libs/sky130_hd_usable.lib). Every native result is verified (in-repo CEC) and its seconds are wall-clock on THIS machine.

    python scripts/native_h2h.py --out benchmarks/reports/h2h_sky130_native.jsonl [names...]
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evohdl.eda import native  # noqa: E402
from evohdl.eda.elaborate import elaborate_variants  # noqa: E402
from evohdl.eda.flow import run_flow  # noqa: E402
from evohdl.eda.liberty import load_liberty  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*")
    ap.add_argument("--lib", default=str(ROOT / "libs" / "sky130_hd_usable.lib"))
    ap.add_argument("--out", default=str(ROOT / "benchmarks" / "reports" / "h2h_sky130_native.jsonl"))
    ap.add_argument("--effort", type=int, default=2)
    a = ap.parse_args()
    if not native.available():
        raise SystemExit("native kernel not available: " + native.last_error())
    lib = load_liberty(a.lib)
    suite = {b["name"]: b for b in json.loads((ROOT / "benchmarks" / "suite.json").read_text())["benchmarks"]}
    ref = {}
    for fn in ("h2h_sky130_v7.jsonl", "scale_sky130.jsonl"):
        p = ROOT / "benchmarks" / "reports" / fn
        if p.exists():
            for l in p.read_text().splitlines():
                r = json.loads(l)
                ref.setdefault(r["name"], r)
    names = a.names or [n for n in suite if n in ref]
    for n in names:
        b = suite.get(n)
        files = [ROOT / f for f in b["files"]] if b else [ROOT / "benchmarks" / "rtl" / f"{n}.v"]
        top = b["top"] if b else n
        src = "\n".join(f.read_text() for f in files)
        t0 = time.time()
        vs = elaborate_variants(src, top)
        r = run_flow(vs[0], lib, top, a.effort, "area", 5.0, alts=vs[1:])
        dt = time.time() - t0
        rr = ref.get(n, {})
        ys = [x for x in (rr.get("yosys_default"), rr.get("yosys_area_strong"), rr.get("yosys")) if x]
        best = min(ys) if ys else None
        row = {"name": n, "raw_ands": r["ands_before"], "native_cpp": r["area"], "cells": r["cells"], "verified": r["verified"],
               "native_cpp_s": round(dt, 2), "python_native_prev": rr.get("native"), "python_prev_s": rr.get("native_s"),
               "yosys_best": best, "vs_yosys_pct": round(100 * (r["area"] / best - 1), 2) if best else None}
        print(json.dumps(row), flush=True)
        with open(a.out, "a") as fh:
            fh.write(json.dumps(row) + "\n")


if __name__ == "__main__":
    main()
