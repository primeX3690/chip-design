#!/usr/bin/env python3
"""Scale runs: native flow (+ optionally Yosys+ABC) on benchmarks/rtl/<name>.v, one JSON line per design appended to --out.

    python scripts/scale_direct.py --lib libs/sky130_hd_usable.lib --out benchmarks/reports/scale_sky130.jsonl add64 mul16 mul32 mul64
    python scripts/scale_direct.py --no-yosys mul128        # native only (mul128: ~15 min, ~1.4 GB)
Run on an otherwise idle machine if you quote the timings (the flow is single-threaded)."""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evohdl.eda.elaborate import elaborate  # noqa: E402
from evohdl.eda.flow import run_flow  # noqa: E402
from evohdl.eda.liberty import load_liberty  # noqa: E402


def yosys_area(f: Path, top: str, lib: str, timeout: int):
    ys = (f"read_verilog -sv {f}\nhierarchy -check -top {top}\nsynth -top {top} -flatten\nabc -liberty {lib}\n"
          f"opt_clean -purge\nstat -liberty {lib}\n")
    t = time.time()
    try:
        out = subprocess.run(["yosys", "-Q", "-p", ys], capture_output=True, text=True, timeout=timeout).stdout
    except subprocess.TimeoutExpired:
        return None, round(time.time() - t, 1)
    m = re.findall(r"Chip area for (?:top )?module '[^']*': ([0-9.]+)", out)
    return (float(m[-1]) if m else None), round(time.time() - t, 1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="+")
    ap.add_argument("--lib", default=str(ROOT / "libs" / "sky130_hd_usable.lib"))
    ap.add_argument("--out", default=str(ROOT / "benchmarks" / "reports" / "scale_sky130.jsonl"))
    ap.add_argument("--no-yosys", action="store_true")
    ap.add_argument("--yosys-timeout", type=int, default=2700)
    a = ap.parse_args()
    lib = load_liberty(a.lib)
    for n in a.names:
        f = ROOT / "benchmarks" / "rtl" / f"{n}.v"
        row = {"name": n}
        if not a.no_yosys:
            row["yosys"], row["yosys_s"] = yosys_area(f, n, str(Path(a.lib).resolve()), a.yosys_timeout)
        g = elaborate(f.read_text(), n)
        row["raw_ands"] = g.cleanup().num_ands()
        t = time.time()
        r = run_flow(g, lib, n, 2, "area", 10.0)
        row.update(opt_ands=r["ands_after"], native=r["area"], verified=r["verified"], native_s=round(time.time() - t, 1))
        if row.get("yosys"):
            row["pct"] = round(100 * (r["area"] / row["yosys"] - 1), 1)
        print(json.dumps(row), flush=True)
        with open(a.out, "a") as fh:
            fh.write(json.dumps(row) + "\n")


if __name__ == "__main__":
    main()
