#!/usr/bin/env python3
"""Scale runs of the C++ kernel flow on benchmarks/large/*.v (and benchmarks/rtl/<n>.v): one JSON line per design.
Reports raw/optimized AND counts, mapped cells and area, verification status, wall-clock per stage and peak RSS.
    python scripts/scale_native.py --out benchmarks/reports/scale_native.jsonl lg_mul96 mul128 ..."""
import argparse, json, resource, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evohdl.eda import native  # noqa: E402
from evohdl.eda.elaborate import elaborate  # noqa: E402
from evohdl.eda.flow import run_flow  # noqa: E402
from evohdl.eda.liberty import load_liberty  # noqa: E402


def find(n):
    for d in ("large", "rtl"):
        p = ROOT / "benchmarks" / d / f"{n}.v"
        if p.exists():
            return p
    raise SystemExit(f"no benchmark {n}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="+")
    ap.add_argument("--lib", default=str(ROOT / "libs" / "sky130_hd_usable.lib"))
    ap.add_argument("--out", default=str(ROOT / "benchmarks" / "reports" / "scale_native.jsonl"))
    a = ap.parse_args()
    assert native.available(), native.last_error()
    lib = load_liberty(a.lib)
    for n in a.names:
        f = find(n)
        t0 = time.time()
        g = elaborate(f.read_text(), n)
        t_el = time.time() - t0
        r = run_flow(g, lib, n, 2, "area", 10.0)
        row = {"name": n, "raw_ands": r["ands_before"], "opt_ands": r["ands_after"], "cells": r["cells"], "area_um2": r["area"],
               "verified": r["verified"], "verify_method": r["verify_map_method"], "elab_s": round(t_el, 2),
               "flow_s": r["seconds"], "stage_s": r["stage_seconds"], "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
               "kernel": "cpp"}
        print(json.dumps(row), flush=True)
        with open(a.out, "a") as fh:
            fh.write(json.dumps(row) + "\n")


if __name__ == "__main__":
    import threading
    sys.setrecursionlimit(1_000_000)               # very wide expressions (1024-term sums) nest deeply in the parser AST
    threading.stack_size(512 * 1024 * 1024)
    t = threading.Thread(target=main)
    t.start()
    t.join()
