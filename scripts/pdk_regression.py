#!/usr/bin/env python3
"""Automated multi-PDK / multi-corner PPA regression with an independent timing check.

For one synthesis library (--lib) it builds four netlists per design (Yosys area, Yosys delay, native area, native fast), then
evaluates each netlist under every --eval corner library with BOTH the in-repo STA and OpenSTA (same netlist, same Liberty),
writes JSONL rows and a Markdown report. Combinational designs only (OpenSTA arrival = worst in->out path).
  python3 scripts/pdk_regression.py --label sky130 --lib libs/sky130_hd_usable.lib \
      --eval tt=libs/corners/sky130_hd_tt_025C_1v80_usable.lib ff=... ss=... --designs add16 cmp16 --out out.jsonl --md out.md
Set OPENSTA=/path/to/sta."""
import argparse, json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
src = (ROOT / "scripts" / "ppa_h2h.py").read_text().replace("\nmain()\n", "\n")
ppa = {"__name__": "ppa", "__file__": str(ROOT / "scripts" / "ppa_h2h.py")}; exec(compile(src, "ppa", "exec"), ppa)
from evohdl.eda.elaborate import elaborate_variants
from evohdl.eda.flow import run_flow
from evohdl.eda.liberty import load_liberty
from evohdl.eda.netlist_read import read_verilog_netlist
from evohdl.eda.sta import analyze, Constraints
STA = os.environ.get("OPENSTA") or shutil.which("sta") or "/tmp/OpenSTA/build/sta"


def opensta(verilog, top, libpath, wlm):
    with tempfile.TemporaryDirectory() as td:
        (Path(td) / "n.v").write_text(verilog)
        extra = f"set_wire_load_model -name {wlm}\nset_wire_load_mode top\n" if wlm else ""
        tcl = (f"read_liberty {libpath}\nread_verilog {td}/n.v\nlink_design {top}\ncreate_clock -name v -period 100\n"
               f"set_input_delay 0 -clock v [all_inputs]\nset_output_delay 0 -clock v [all_outputs]\nset_input_transition 0.05 [all_inputs]\n"
               f"set_load 0.005 [all_outputs]\n{extra}report_checks -path_delay max -digits 4\nexit\n")
        (Path(td) / "r.tcl").write_text(tcl)
        out = subprocess.run([STA, "-no_splash", "-exit", str(Path(td) / "r.tcl")], capture_output=True, text=True, timeout=180).stdout
        m = re.findall(r"([\d.]+)\s+data arrival time", out)
        return float(m[-1]) if m else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True); ap.add_argument("--lib", required=True); ap.add_argument("--eval", nargs="*", default=[])
    ap.add_argument("--designs", nargs="+", required=True); ap.add_argument("--out", required=True); ap.add_argument("--md")
    a = ap.parse_args()
    libp = str(Path(a.lib).resolve()); lib = load_liberty(libp)
    evals = {"synth": libp}
    for e in a.eval:
        k, v = e.split("=", 1); evals[k] = str(Path(v).resolve())
    elibs = {k: load_liberty(v) for k, v in evals.items()}
    suite = {b["name"]: b for b in json.loads((ROOT / "benchmarks" / "suite.json").read_text())["benchmarks"]}
    rows = []
    for n in a.designs:
        b = suite[n]; files = [str(ROOT / f) for f in b["files"]]; text = "\n".join(Path(f).read_text() for f in files)
        nets = {}
        for k, sc in (("yosys_area", ppa["AREA_SCRIPT"]), ("yosys_delay", ppa["DELAY_SCRIPT"])):
            txt, _ = ppa["yosys_netlist"](files, b["top"], libp, sc, False)
            nets[k] = read_verilog_netlist(txt, lib, b["top"]) if txt else None
        v0 = elaborate_variants(text, b["top"]); v1 = elaborate_variants(text, b["top"], speed=True)
        nets["native_area"] = run_flow(v0[0], lib, b["top"], 2, "area", 5.0, alts=v0[1:])["netlist"]
        nets["native_fast"] = run_flow(v1[0], lib, b["top"], 2, "delay", 5.0, alts=v1[1:])["netlist"]
        for k, nl in nets.items():
            if nl is None:
                continue
            row = {"pdk": a.label, "design": n, "netlist": k, "area": round(nl.area(lib), 2), "corners": {}}
            ver = nl.to_verilog(lib)
            for cname, el in elibs.items():
                wlm = el.default_wire_load
                ours = analyze(nl, el, Constraints(period=100.0, clock_port=nl.clock, wire_model="liberty" if wlm else "none")).min_period
                ref = opensta(ver, b["top"], evals[cname], wlm)
                row["corners"][cname] = {"ours_ns": round(ours, 4), "opensta_ns": ref, "ratio": round(ours / ref, 3) if ref else None}
            rows.append(row); open(a.out, "a").write(json.dumps(row) + "\n"); print(json.dumps(row), flush=True)
    if a.md:
        L = [f"# PPA regression: {a.label}", "", f"Synthesised with `{Path(a.lib).name}`; timing = worst in->out arrival (ns) from OpenSTA with the library's wire-load model where it has one; ratio = in-repo STA / OpenSTA.", ""]
        cs = list(evals)
        L += ["| design | netlist | area | " + " | ".join(f"{c} OpenSTA (ratio)" for c in cs) + " |", "|---|---|---:|" + "---:|" * len(cs)]
        for r in rows:
            L.append(f"| {r['design']} | {r['netlist']} | {r['area']} | " + " | ".join(f"{r['corners'][c]['opensta_ns']} ({r['corners'][c]['ratio']})" for c in cs) + " |")
        Path(a.md).write_text("\n".join(L) + "\n")
main()
