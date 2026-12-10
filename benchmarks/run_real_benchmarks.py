#!/usr/bin/env python3
"""Flat (non-tiled, non-deduplicated) benchmarks on public designs: EPFL combinational suite and RISC-V modules/cores.

    python benchmarks/run_real_benchmarks.py                                  # bundled EPFL subset + PicoRV32 ALU
    python benchmarks/run_real_benchmarks.py --epfl-dir benchmarks/external/benchmarks
    python benchmarks/run_real_benchmarks.py --design ibex_alu=ibex_alu:path/a.sv,path/b.sv

baseline  = direct technology mapping of the input logic (no optimisation)
optimized = in-repo optimisation flow; kept ONLY if proven equivalent to the input (CEC PASS)
Area/period come from the in-repo mapper and STA with the Sky130 liberty: pre-layout estimates, NOT OpenSTA sign-off.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from evohdl.eda.elaborate import elaborate                       # noqa: E402
from evohdl.eda.flow import run_flow                             # noqa: E402
from evohdl.eda.liberty import load_liberty                      # noqa: E402
from evohdl.eda.opt import balance, rewrite                      # noqa: E402
from evohdl.eda.sta import Constraints, analyze                  # noqa: E402
from evohdl.eda.techmap import TechMapper, techmap                # noqa: E402
from verification.blif import read_blif, write_blif              # noqa: E402
from verification.cec_checker import verify_aigs, verify_equivalence  # noqa: E402

LIB = ROOT / "libs" / "sky130_hd_usable.lib"
RISCV_DEFAULT = [("picorv32_alu", "picorv32_alu", [ROOT / "designs" / "seed" / "picorv32_alu.v"])]


def top_of(text: str) -> str:
    return re.search(r"^\s*module\s+(\w+)", text, re.M).group(1)


def load_design(files, top: str, yosys_frontend: bool = False):
    """-> (aig, frontend). Native elaborator first; Yosys -> BLIF for what it cannot read (full cores, SystemVerilog)."""
    files = [Path(f) for f in files]
    if len(files) == 1 and files[0].suffix == ".blif":
        return read_blif(files[0].read_text()), "blif"
    if not yosys_frontend:
        try:
            return elaborate("\n".join(f.read_text() for f in files), top), "native"
        except Exception as exc:
            if not shutil.which("yosys"):
                raise RuntimeError(f"native elaborator: {exc}; install Yosys for this design") from exc
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "d.blif"
        reads = "".join(f"read_verilog -sv {f.resolve()}\n" for f in files)
        (Path(td) / "s.ys").write_text(f"{reads}hierarchy -check -top {top}\nsynth -flatten -top {top}\n"
                                       f"dffunmap\nabc -g AND\nopt_clean\nwrite_blif {out}\n")
        r = subprocess.run(["yosys", "-q", "-s", str(Path(td) / "s.ys")], capture_output=True, text=True, timeout=1800)
        if r.returncode:
            raise RuntimeError(f"yosys frontend failed: {r.stderr[-300:]}")
        return read_blif(out.read_text()), "yosys"


def map_design(aig, lib, name: str, and_inverter_map: bool):
    if not and_inverter_map:
        return techmap(aig, lib, "area", name)
    cells = {"sky130_fd_sc_hd__and2_1", "sky130_fd_sc_hd__inv_1"}
    if not cells <= lib.cells.keys():
        raise ValueError("AND/inverter mapping requires the Sky130 and2_1 and inv_1 cells")
    limited = lib.without(lib.cells.keys() - cells)
    return TechMapper(limited, objective="area", k=2, max_cuts=1, recovery_passes=0).map(aig, name)


def run_one(name: str, suite: str, files, top: str, lib, effort: int, out_dir: Path,
            yosys_frontend: bool = False, fast: bool = False, rewrite_balance: bool = False,
            cec_engine: str = "native", cec_timeout: float = 120.0, and_inverter_map: bool = False) -> dict:
    row = {"name": name, "suite": suite, "files": [Path(f).name for f in files]}
    try:
        digest = hashlib.sha256()
        for path in files:
            with Path(path).open("rb") as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(chunk)
        row["sha256"] = digest.hexdigest()[:16]
        aig, row["frontend"] = load_design(files, top, yosys_frontend)
        gold = aig.cleanup()
        base = map_design(gold, lib, name, and_inverter_map)
        if rewrite_balance:
            start = perf_counter()
            optimized = balance(rewrite(gold))
            netlist = map_design(optimized, lib, name, and_inverter_map)
            res = {"netlist": netlist, "ands_after": optimized.num_ands(),
                   "seconds": round(perf_counter() - start, 3)}
        else:
            res = run_flow(gold, lib, name=name, effort=effort, fast=fast)
        golden_blif = write_blif(gold) if cec_engine == "abc" else None
        for tag, nl in (("baseline", base), ("optimized", res["netlist"])):
            mapped = nl.to_aig(lib)
            if golden_blif is None:
                v = verify_aigs(gold, mapped)
            else:
                v = verify_equivalence(golden_blif, write_blif(mapped), "top", fmt="blif", engines=("abc",),
                                       timeout=cec_timeout)
            sta = analyze(nl, lib, Constraints(period=10.0, clock_port=nl.clock))
            row[tag] = {"cells": len(nl.cells), "area_um2": round(nl.area(lib), 2),
                        "min_period_ns": round(sta.min_period, 3), "cec": v.status, "cec_detail": v.detail,
                        "cec_engine": v.engine}
        row.update(ands_input=gold.num_ands(), ands_optimized=res["ands_after"], latches=len(gold.latches),
                   seconds=res["seconds"])
        ok = row["baseline"]["cec"] == row["optimized"]["cec"] == "PASS"
        row["status"] = "CEC_PASS" if ok else "REJECTED"
        if ok:
            row["area_delta_pct"] = round(100 * (row["optimized"]["area_um2"] / row["baseline"]["area_um2"] - 1), 2)
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{name}.v").write_text(res["netlist"].to_verilog(lib))
    except Exception as exc:
        row.update(status="UNSUPPORTED", error=f"{type(exc).__name__}: {exc}"[:300])
    return row


def markdown(rows) -> str:
    out = ["# Flat Real-World RTL Optimization Benchmarks", "",
           "Flat designs, no tiling, no deduplication. Area and period are in-repo pre-layout estimates "
           "(Sky130 liberty); they are not OpenSTA or post-route results.",
           "The baseline is a direct unoptimised mapping, NOT Yosys/ABC or a commercial tool, so the delta is not a competitive comparison.", "",
           "| design | suite | ANDs in -> opt | base area um2 | opt area um2 | area delta | base / opt period ns | status |",
           "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if r["status"] == "CEC_PASS":
            b, o = r["baseline"], r["optimized"]
            out.append(f"| {r['name']} | {r['suite']} | {r['ands_input']} -> {r['ands_optimized']} | {b['area_um2']} | "
                       f"{o['area_um2']} | {r['area_delta_pct']:+.2f}% | {b['min_period_ns']} / {o['min_period_ns']} | CEC PASS |")
        else:
            out.append(f"| {r['name']} | {r['suite']} | - | - | - | - | - | {r['status']} |")
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--epfl-dir", type=Path, default=ROOT / "benchmarks" / "epfl",
                    help="an EPFL design directory or the upstream arithmetic/random_control checkout")
    ap.add_argument("--epfl-format", choices=("verilog", "blif"), default="verilog",
                    help="preferred upstream representation when both formats are available")
    ap.add_argument("--yosys-frontend", action="store_true", help="read RTL directly with Yosys")
    ap.add_argument("--design", action="append", default=[], help="name=top:file1,file2 (RISC-V module or core)")
    ap.add_argument("--only", help="comma separated design names")
    ap.add_argument("--effort", type=int, default=2)
    ap.add_argument("--fast", action="store_true", help="use the reduced mapping search with the same CEC checks")
    ap.add_argument("--rewrite-balance", action="store_true", help="rewrite and balance once before mapping")
    ap.add_argument("--and-inverter-map", action="store_true", help="use only Sky130 AND and inverter cells for both mappings")
    ap.add_argument("--cec-engine", choices=("native", "abc"), default="native",
                    help="prove both mapped netlists with the selected equivalence checker")
    ap.add_argument("--cec-timeout", type=float, default=120.0, help="wall time in seconds per ABC proof")
    ap.add_argument("--out", default=str(ROOT / "benchmarks" / "real_results.json"))
    ap.add_argument("--checkpoint", type=Path, help="save completed rows after each design")
    ap.add_argument("--netlists", default=str(ROOT / "build" / "real_netlists"))
    a = ap.parse_args(argv)
    if a.and_inverter_map and not a.rewrite_balance:
        ap.error("--and-inverter-map requires --rewrite-balance")
    if not math.isfinite(a.cec_timeout) or a.cec_timeout <= 0:
        ap.error("--cec-timeout must be positive and finite")
    lib = load_liberty(str(LIB))
    epfl_dirs = [d for d in (a.epfl_dir / "arithmetic", a.epfl_dir / "random_control") if d.is_dir()]
    epfl_files = {}
    preferred = ".blif" if a.epfl_format == "blif" else ".v"
    for directory in epfl_dirs or [a.epfl_dir]:
        for source in sorted(directory.glob("*")):
            if source.suffix in {".v", ".blif"} and (source.suffix == preferred or source.stem not in epfl_files):
                epfl_files[source.stem] = source
    if not epfl_files:
        ap.error(f"no EPFL designs found in {a.epfl_dir}")
    jobs = [(name, "EPFL", [f], None) for name, f in sorted(epfl_files.items())]
    jobs += [(n, "RISC-V", f, t) for n, t, f in RISCV_DEFAULT]
    for spec in a.design:
        name, rest = spec.split("=", 1)
        top, files = rest.split(":", 1)
        jobs.append((name, "RISC-V", [Path(x) for x in files.split(",")], top))
    if a.only:
        by_name = {job[0]: job for job in jobs}
        selected = list(dict.fromkeys(a.only.split(",")))
        missing = [name for name in selected if name not in by_name]
        if missing:
            ap.error("unknown designs: " + ", ".join(missing))
        jobs = [by_name[name] for name in selected]
    if not jobs:
        print("no designs selected", file=sys.stderr)
        return 2
    if a.checkpoint and a.checkpoint.resolve() == Path(a.out).resolve():
        ap.error("--checkpoint must differ from --out")
    data = {"library": LIB.name, "effort": a.effort, "fast": a.fast,
            "search": "rewrite-balance" if a.rewrite_balance else "flow", "cec_engine": a.cec_engine, "rows": []}
    if a.and_inverter_map:
        data["mapping"] = "and-inverter"
    if a.cec_engine == "abc":
        data["cec_timeout"] = a.cec_timeout
    if a.checkpoint:
        a.checkpoint.parent.mkdir(parents=True, exist_ok=True)
    rows = data["rows"]
    for name, suite, files, top in jobs:
        if top is None:
            top = "blif" if Path(files[0]).suffix == ".blif" else top_of(Path(files[0]).read_text())
        rows.append(run_one(name, suite, files, top, lib, a.effort, Path(a.netlists), a.yosys_frontend, a.fast,
                            a.rewrite_balance, a.cec_engine, a.cec_timeout, a.and_inverter_map))
        if a.checkpoint:
            temporary = a.checkpoint.with_suffix(a.checkpoint.suffix + ".tmp")
            temporary.write_text(json.dumps({**data, "complete": False}, indent=1) + "\n")
            temporary.replace(a.checkpoint)
        print(f"{name:16s} {rows[-1]['status']}  {rows[-1].get('area_delta_pct', '')} {rows[-1].get('error', '')}", flush=True)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({**data, "complete": True}, indent=1) + "\n")
    out.with_suffix(".md").write_text(markdown(rows))
    return 0 if all(r["status"] == "CEC_PASS" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
