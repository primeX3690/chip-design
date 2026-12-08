#!/usr/bin/env python3
"""
Fetch (or, offline, generate) large arithmetic / control benchmarks and report their size.

    python scripts/fetch_benchmarks.py                     # try to download EPFL benchmarks; fall back to generators if offline
    python scripts/fetch_benchmarks.py --offline           # skip the network attempt
    python scripts/fetch_benchmarks.py --ands 1000000      # also write a ~1M-AND generated design as ASCII AIGER

Downloaded files go to benchmarks/epfl_full/ (the EPFL combinational suite from github.com/lsils/benchmarks: adder, bar, div, hyp, log2,
max, multiplier, sin, sqrt, square, arbiter, ctrl, ...). The generated stand-ins (always available) go to benchmarks/generated/ as
`.aag`:  multiplier_<n>, mac_farm_<units>x16 (repeated sub-module), adder_tree_<leaves>.
"""
import argparse, sys, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
EPFL = ["adder", "bar", "div", "hyp", "log2", "max", "multiplier", "sin", "sqrt", "square",
        "arbiter", "cavlc", "ctrl", "dec", "i2c", "int2float", "mem_ctrl", "priority", "router", "voter"]
BASE = "https://raw.githubusercontent.com/lsils/benchmarks/master/{}/{}.v"


def try_download(out: Path) -> int:
    got = 0
    out.mkdir(parents=True, exist_ok=True)
    for n in EPFL:
        kind = "arithmetic" if n in EPFL[:10] else "random_control"
        try:
            data = urllib.request.urlopen(BASE.format(kind, n), timeout=8).read()
        except Exception as e:
            print(f"  {n}: not downloaded ({type(e).__name__})"); 
            if got == 0:
                return 0                                   # first one failing = no network; stop early
            continue
        (out / f"{n}.v").write_bytes(data); got += 1
        print(f"  {n}: {len(data) / 1e3:.0f} kB")
    return got


def generate(out: Path, ands: int):
    from evohdl.eda.bench_io import write_aag
    from evohdl.eda.gen_designs import target_ands
    out.mkdir(parents=True, exist_ok=True)
    for kind, n in [("multiplier", 20000), ("mac_farm", 50000), ("adder_tree", 50000)] + ([("multiplier", ands)] if ands else []):
        t = time.time(); f, desc = target_ands(kind, n); g = f()
        p = out / f"{kind}_{g.num_ands()}.aag"
        p.write_text(write_aag(g))
        print(f"  generated {p.name}: {desc}, {g.num_ands():,} ANDs ({time.time() - t:.1f}s)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--ands", type=int, default=0)
    a = ap.parse_args()
    if not a.offline:
        print("trying EPFL download ...")
        n = try_download(ROOT / "benchmarks" / "epfl_full")
        print(f"downloaded {n} EPFL benchmarks" if n else "network unavailable -> using generators")
    generate(ROOT / "benchmarks" / "generated", a.ands)


if __name__ == "__main__":
    main()
