#!/usr/bin/env python3
"""PPA head-to-head: native flow vs Yosys 0.33/ABC, all netlists measured by the SAME engine (evohdl.eda.sta, same
Liberty) and checked by the SAME SAT equivalence (netlist -> AIG vs RTL). Metrics: area, min clock period / critical
delay, estimated power. NOT signoff timing: one corner, no wires, our own STA on both sides."""
import argparse, json, re, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evohdl.eda.elaborate import elaborate_variants
from evohdl.eda.flow import run_flow, verify
from evohdl.eda.liberty import load_liberty
from evohdl.eda.netlist_read import read_verilog_netlist
from evohdl.eda.sta import analyze, estimate_power, Constraints

AREA_SCRIPT = "strash;dc2;dc2;dch -f;map -a"                  # ABC area-oriented
DELAY_SCRIPT = "strash;dc2;dc2;dch -f;map;topo;buffer -c"     # ABC delay-oriented map, area recovery


def yosys_netlist(files, top, lib, script, seq, timeout=250):
    with tempfile.TemporaryDirectory() as td:
        abc = f"abc -liberty {lib}"
        if script:
            (Path(td) / "abc.script").write_text(script.replace(";", "\n") + "\n")
            abc += f" -script {Path(td) / 'abc.script'}"
        ys = "\n".join(f"read_verilog -sv {f}" for f in files) + f"\nhierarchy -check -top {top}\nsynth -top {top} -flatten\n"
        if seq:
            ys += f"dfflibmap -liberty {lib}\n"
        out = Path(td) / "o.v"
        ys += abc + "\nopt_clean -purge\n"
        ys += f"write_verilog -noattr -noexpr {out}\n"
        t = time.time()
        try:
            subprocess.run(["yosys", "-Q", "-q", "-p", ys], capture_output=True, text=True, timeout=timeout, cwd=td)
        except subprocess.TimeoutExpired:
            return None, 0
        return (out.read_text() if out.exists() else None), time.time() - t


class _Timeout(Exception):
    pass


def equiv_with_timeout(ref, nl, lib, secs=40):
    """SAT equivalence of a foreign netlist vs the RTL AIG; multiplier-like miters can exceed any conflict budget, so
    bound wall time and report 'timeout' instead of hanging."""
    import signal
    def h(*_):
        raise _Timeout()
    old = signal.signal(signal.SIGALRM, h); signal.alarm(secs)
    try:
        return verify(ref, nl.to_aig(lib).cleanup(), 2000).status
    except _Timeout:
        return "timeout (not proven)"
    finally:
        signal.alarm(0); signal.signal(signal.SIGALRM, old)


def measure(nl, lib, period):
    cons = Constraints(period=period, clock_port=nl.clock, wire_model="liberty")      # library wire-load table (agrees with OpenSTA WLM within ~6%)
    sta = analyze(nl, lib, cons)
    pw = estimate_power(nl, lib, cons)
    return {"area": round(nl.area(lib), 2), "min_period": round(sta.min_period, 4), "power_uW": round(pw["total_uW"], 3)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="+"); ap.add_argument("--lib", required=True); ap.add_argument("--out", required=True)
    ap.add_argument("--period", type=float, default=5.0); ap.add_argument("--no-delay-mode", action="store_true")
    a = ap.parse_args()
    a.lib = str(Path(a.lib).resolve()); lib = load_liberty(a.lib)
    suite = {b["name"]: b for b in json.loads((ROOT / "benchmarks" / "suite.json").read_text())["benchmarks"]}
    for n in a.names:
        b = suite[n]; files = [str(ROOT / f) for f in b["files"]]
        src = "\n".join(Path(f).read_text() for f in files); seq = bool(re.search(r"posedge|negedge", src))
        vs = elaborate_variants(src, b["top"]); ref = vs[0].cleanup()
        row = {"name": n}
        for k, sc in (("yosys_area", AREA_SCRIPT), ("yosys_delay", DELAY_SCRIPT)):
            txt, ts = yosys_netlist(files, b["top"], a.lib, sc, seq)
            try:
                nl = read_verilog_netlist(txt, lib, b["top"])
                row[k] = measure(nl, lib, a.period)
                row[k]["equiv"] = "n/a (sequential)" if seq else equiv_with_timeout(ref, nl, lib)
            except Exception as e:                    # noqa
                row[k] = {"error": str(e)[:120]}
        vv = elaborate_variants(src, b["top"], speed=True)
        runs = [("native_area", "area", vs, None)]
        if not a.no_delay_mode:
            runs.append(("native_delay", "delay", vv, None))
            ty = row.get("yosys_delay", {}).get("min_period")
            if ty:                                          # iso-timing point: smallest native netlist that is at least as fast as Yosys' fast netlist
                runs.append(("native_iso_timing", "delay", vv, ty))
        for k, obj, variants, tgt in runs:
            t = time.time()
            r = run_flow(variants[0], lib, b["top"], 2, obj, a.period, alts=variants[1:], target_period=tgt, wire_model="liberty")
            row[k] = measure(r["netlist"], lib, a.period); row[k]["verified"] = r["verified"]; row[k]["s"] = round(time.time() - t, 1)
        print(json.dumps(row), flush=True)
        with open(a.out, "a") as f:
            f.write(json.dumps(row) + "\n")

main()
