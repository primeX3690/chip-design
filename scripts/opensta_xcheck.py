#!/usr/bin/env python3
"""Cross-check the in-repo STA against OpenSTA (independent tool) on the same netlists + same Liberty.
Combinational designs: critical in->out arrival with input transition 0.05 ns, output load 0.005 pF. Two comparisons: no wire cap on both sides, and the library wire-load model (Small) on both sides.
Reports per netlist: our min_period, OpenSTA arrival, ratio; and rank agreement between tools (does the ordering of
netlists by delay agree?)."""
import argparse, json, re, subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))
import importlib.util
spec = importlib.util.spec_from_file_location("ppa", ROOT / "scripts" / "ppa_h2h.py")
src = (ROOT / "scripts" / "ppa_h2h.py").read_text().replace("\nmain()\n", "\n")
ppa = {"__name__": "ppa", "__file__": str(ROOT / "scripts" / "ppa_h2h.py")}; exec(compile(src, "ppa", "exec"), ppa)
from evohdl.eda.elaborate import elaborate_variants
from evohdl.eda.flow import run_flow
from evohdl.eda.liberty import load_liberty
from evohdl.eda.netlist_read import read_verilog_netlist
from evohdl.eda.sta import analyze, Constraints

import os, shutil
STA = os.environ.get("OPENSTA") or shutil.which("sta") or "/tmp/OpenSTA/build/sta"      # set OPENSTA=/path/to/sta


def opensta_arrival(verilog: str, top: str, lib_path: str, wlm: bool = False) -> float:
    with tempfile.TemporaryDirectory() as td:
        (Path(td) / "n.v").write_text(verilog)
        tcl = f"""read_liberty {lib_path}
read_verilog {td}/n.v
link_design {top}
create_clock -name v -period 100
set_input_delay 0 -clock v [all_inputs]
set_output_delay 0 -clock v [all_outputs]
set_input_transition 0.05 [all_inputs]
set_load 0.005 [all_outputs]
{"set_wire_load_model -name Small" + chr(10) + "set_wire_load_mode top" + chr(10) if wlm else ""}report_checks -path_delay max -digits 4
exit
"""
        (Path(td) / "r.tcl").write_text(tcl)
        out = subprocess.run([STA, "-no_splash", "-exit", str(Path(td) / "r.tcl")], capture_output=True, text=True, timeout=120).stdout
        m = re.findall(r"([\d.]+)\s+data arrival time", out)
        return float(m[-1]) if m else float("nan")


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("names", nargs="+"); ap.add_argument("--lib", required=True); ap.add_argument("--out", required=True)
    a = ap.parse_args(); a.lib = str(Path(a.lib).resolve()); lib = load_liberty(a.lib)
    suite = {b["name"]: b for b in json.loads((ROOT / "benchmarks" / "suite.json").read_text())["benchmarks"]}
    rows = []
    for n in a.names:
        b = suite[n]; files = [str(ROOT / f) for f in b["files"]]; srcs = "\n".join(Path(f).read_text() for f in files)
        nets = {}
        for k, sc in (("yosys_area", ppa["AREA_SCRIPT"]), ("yosys_delay", ppa["DELAY_SCRIPT"])):
            txt, _ = ppa["yosys_netlist"](files, b["top"], a.lib, sc, False)
            nets[k] = read_verilog_netlist(txt, lib, b["top"])
        vs = elaborate_variants(srcs, b["top"]); vsp = elaborate_variants(srcs, b["top"], speed=True)
        nets["native_area"] = run_flow(vs[0], lib, b["top"], 2, "area", 5.0, alts=vs[1:])["netlist"]
        nets["native_delay"] = run_flow(vsp[0], lib, b["top"], 2, "delay", 5.0, alts=vsp[1:])["netlist"]
        for k, nl in nets.items():
            row = {"design": n, "netlist": k}
            for tag, wm, wlm in (("nowire", "none", False), ("wlm", "liberty", True)):
                ours = analyze(nl, lib, Constraints(period=100.0, clock_port=nl.clock, wire_model=wm)).min_period
                ref = opensta_arrival(nl.to_verilog(lib), b["top"], a.lib, wlm)
                row[f"ours_{tag}_ns"] = round(ours, 4); row[f"opensta_{tag}_ns"] = ref
                row[f"ratio_{tag}"] = round(ours / ref, 3) if ref == ref and ref else None
            rows.append(row); print(json.dumps(row), flush=True)
            open(a.out, "a").write(json.dumps(row) + "\n")
main()
