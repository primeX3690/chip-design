#!/usr/bin/env python3
"""Direct head-to-head: Yosys+ABC (default and area_strong scripts) vs the native flow, same Liberty, same cell set.
No sandboxing wrapper -- just subprocess. Appends one JSON line per benchmark to --out.

    python scripts/h2h_direct.py --lib libs/sky130_hd_usable.lib --out benchmarks/reports/h2h_sky130.jsonl add16 mul8 ..."""
import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evohdl.eda.elaborate import elaborate_variants  # noqa: E402
from evohdl.eda.flow import run_flow  # noqa: E402
from evohdl.eda.liberty import load_liberty  # noqa: E402

AREA_STRONG = "strash;dc2;dc2;dch -f;map -a"
AREA = re.compile(r"Chip area for (?:top )?module '[^']*': ([0-9.]+)")


def yosys_area(files, top, lib, script, sequential, timeout):
    with tempfile.TemporaryDirectory() as td:
        if script:
            (Path(td) / "abc.script").write_text(script.replace(";", "\n") + "\n")
        abc = f"abc -liberty {lib}" + (f" -script {Path(td) / 'abc.script'}" if script else "")
        ys = "\n".join(f"read_verilog -sv {f}" for f in files) + f"\nhierarchy -check -top {top}\nsynth -top {top} -flatten\n"
        if sequential:
            ys += f"dfflibmap -liberty {lib}\n"
        ys += abc + f"\nopt_clean -purge\nstat -liberty {lib}\n"
        t = time.time()
        try:
            r = subprocess.run(["yosys", "-Q", "-p", ys], capture_output=True, text=True, timeout=timeout, cwd=td)
        except subprocess.TimeoutExpired:
            return None, "timeout"
        m = AREA.findall(r.stdout)
        return (float(m[-1]) if m else None), (None if m else (r.stdout + r.stderr)[-200:])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="+")
    ap.add_argument("--lib", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--timeout", type=float, default=250)
    ap.add_argument("--effort", type=int, default=2)
    a = ap.parse_args()
    a.lib = str(Path(a.lib).resolve())          # yosys runs in a temp cwd: the Liberty path must be absolute
    suite = {b["name"]: b for b in json.loads((ROOT / "benchmarks" / "suite.json").read_text())["benchmarks"]}
    lib = load_liberty(a.lib)
    for n in a.names:
        b = suite[n]
        files = [str(ROOT / f) for f in b["files"]]
        src = "\n".join(Path(f).read_text() for f in files)
        seq = bool(re.search(r"posedge|negedge", src))
        row = {"name": n, "sequential": seq}
        for k, sc in (("yosys_default", None), ("yosys_area_strong", AREA_STRONG)):
            t = time.time()
            row[k], err = yosys_area(files, b["top"], a.lib, sc, seq, a.timeout)
            row[k + "_s"] = round(time.time() - t, 1)
            if err:
                row[k + "_err"] = err
        t = time.time()
        try:
            vs = elaborate_variants(src, b["top"])
            r = run_flow(vs[0], lib, b["top"], a.effort, "area", 5.0, alts=vs[1:])
            row.update(native=round(r["area"], 3), native_cells=r["cells"], native_verified=r["verified"],
                       native_method=f"{r['verify_opt_method']}/{r['verify_map_method']}")
        except Exception as e:  # noqa: BLE001
            row["native_err"] = f"{type(e).__name__}: {str(e)[:150]}"
        row["native_s"] = round(time.time() - t, 1)
        best = min([v for v in (row.get("yosys_default"), row.get("yosys_area_strong")) if v] or [0]) or None
        if best and row.get("native"):
            row["native_vs_best_yosys_pct"] = round((row["native"] / best - 1) * 100, 1)
        print(json.dumps(row))
        with open(a.out, "a") as f:
            f.write(json.dumps(row) + "\n")


if __name__ == "__main__":
    main()
