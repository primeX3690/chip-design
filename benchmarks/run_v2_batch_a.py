"""Measure one Batch A comparison arm per process for independent peak RSS."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from benchmarks.industry_ppa_netlist import lint, net_name
from evohdl.eda.cec import sequential_equiv_matched
from evohdl.eda.elaborate import elaborate
from evohdl.eda.flow import run_flow_rtl
from evohdl.eda.lec import bus_verilog, yosys_lec
from evohdl.eda.liberty import load_liberty
from evohdl.eda.netlist import NCell, Netlist
from evohdl.eda.power_opt import PowerOptions, apply, cycle_view
from evohdl.eda.sta import Constraints
from evohdl.eda.techmap import techmap


LIB = ROOT / "libs/sky130_fd_sc_hd__tt_025C_1v80.lib"


def yosys(work, name, script):
    (work / f"{name}.ys").write_text("\n".join(script) + "\n")
    with (work / f"{name}.log").open("w") as log:
        subprocess.run(["yosys", "-s", f"{name}.ys"], cwd=work, stdout=log, stderr=subprocess.STDOUT,
                       check=True, timeout=300)


def read_mapped(work, netlist, top, lib, name):
    yosys(work, name, [f'read_liberty -lib -ignore_miss_func "{LIB}"', f'read_verilog "{netlist}"',
                       f"hierarchy -check -top {top}", "proc", "check -assert", f"write_json {name}.json"])
    module = json.loads((work / f"{name}.json").read_text())["modules"][top]
    lint(module, lib)
    inputs, outputs, aliases, named = [], [], {}, {}
    for name, p in module["ports"].items():
        if p.get("upto"):
            raise ValueError("ascending port ranges require a lossless mapped netlist reader")
        for i, bit in enumerate(p["bits"], p.get("offset", 0)):
            port = name if len(p["bits"]) == 1 else f"{name}[{i}]"
            if p["direction"] == "input":
                named[bit] = port
                inputs.append(port)
            else:
                aliases[port] = bit
                outputs.append(port)

    def net(bit):
        return named.get(bit, net_name(bit))

    cells = [NCell(name, c["type"], {p: net(bits[0]) for p, bits in c["connections"].items() if bits},
                   tuple(a for a in ("DONT_TOUCH", "NO_RETIME", "keep") if "1" in c["attributes"].get(a, "")))
             for name, c in module["cells"].items()]
    return Netlist(top, inputs, outputs, cells, {p: net(bit) for p, bit in aliases.items()}, "clk" if "clk" in inputs else None)


def opensta(work, top, period, clk, command):
    clocks = f"[get_ports {clk}]" if clk else "{}"
    create = f"create_clock -name bench -period {period} {clocks}" if clk else f"create_clock -name bench -period {period}"
    (work / "metrics.tcl").write_text(f"""read_liberty {LIB}
read_verilog output.v
link_design {top}
set_cmd_units -time ns -capacitance pF
{create}
set ref [get_clocks bench]
set inputs {{}}
foreach p [all_inputs] {{if {{[lsearch -exact {clocks} $p] < 0}} {{lappend inputs $p}}}}
set_input_delay -clock $ref 0 $inputs
set_input_transition 0.05 $inputs
set_output_delay -clock $ref 0 [all_outputs]
set_load 0.01 [all_outputs]
set_power_activity -input -activity 0.1 -duty 0.5
report_worst_slack -max -digits 9
report_power -digits 9
exit
""")
    run = subprocess.run([*shlex.split(command), "-exit", "metrics.tcl"], cwd=work, check=True,
                         text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
    (work / "sta.log").write_text(run.stdout)
    if re.search(r"(?im)^(Error:|Warning:.*(?:not found|black box))", run.stdout):
        raise ValueError("OpenSTA did not link the physical netlist cleanly")
    sl = re.search(r"worst slack\s+(?:max\s+)?([-+.\deE]+)", run.stdout)
    pw = re.search(r"(?m)^Total\s+([-+.\deE]+)\s+([-+.\deE]+)\s+([-+.\deE]+)\s+([-+.\deE]+)", run.stdout)
    if sl is None or pw is None:
        raise ValueError("OpenSTA did not report both timing and power")
    internal, switching, leak, total = (float(v) * 1e6 for v in pw.groups())
    wns = float(sl[1])
    return {"wns_ns": wns, "max_mhz": 1000/(period-wns) if period > wns else None,
            "dynamic_uw": internal + switching, "leakage_uw": leak, "total_uw": total}


def pico(work, arm, lib, period):
    from tapeout_picorv32.synthesize import synth

    base = "abc_liberty" if arm == "yosys" else "evohdl"
    source = ROOT / "tapeout_picorv32/rtl/picorv32.v"
    proof = synth(work, "picorv32", [source], "clk", base)
    if proof["lec"] != "EQUIVALENT":
        raise ValueError(f"PicoRV32 RTL cut-point proof returned {proof['lec']}")
    original = work / f"{base}.v"
    nl = read_mapped(work, original, "picorv32", lib, "input")
    if arm != "batch-a":
        (work / "output.v").write_bytes(original.read_bytes())
        return nl, lib, proof, {}

    cons = Constraints(period=period, clock_port="clk", wire_model="liberty")
    candidate, out_lib, _, _, stats = apply(nl, lib, cons, PowerOptions(True, True, True))
    (work / "output.v").write_text(bus_verilog(candidate, out_lib))
    physical = read_mapped(work, work / "output.v", "picorv32", out_lib, "readback")
    # Match state by preserved instance identity. Yosys may renumber the actual
    # nets during Verilog round-trip so their anonymous numbers are immaterial.
    state = {c.name: f"state{i}" for i, c in enumerate(nl.cells) if lib.cells[c.type].is_ff}

    def view(mapped, library):
        from dataclasses import replace
        domains = {c.pins[roles[2]]: c for c in mapped.cells if (roles := library.cells[c.type].clock_gate)}
        combseq = [c for c in mapped.cells if library.cells[c.type].clock_gate is None]
        if any(c.pins["CLK"] not in {mapped.clock, *domains} for c in combseq if library.cells[c.type].is_ff):
            raise ValueError("PicoRV32 proof found an unexpected clock domain")
        if any(c.pins[library.cells[c.type].clock_gate[0]] != mapped.clock for c in domains.values()):
            raise ValueError("PicoRV32 proof found a gate driven by an unexpected clock")
        model = cycle_view(replace(mapped, cells=combseq), library, domains)
        aig = model.to_aig(library)
        names = {c.pins["Q"]: state[c.name] for c in model.cells if library.cells[c.type].is_ff}
        for latch in aig.latches:
            latch["name"] = names[latch["name"]]
        return aig

    compare = sequential_equiv_matched(view(nl, lib), view(physical, out_lib), 200_000)
    proof.update(batch_a_lec=compare.status, batch_a_proof_engine=compare.method)
    if compare.status != "EQUIVALENT":
        raise ValueError(f"PicoRV32 Batch A physical read-back proof returned {compare.status}: {compare.reason}")
    return physical, out_lib, proof, stats


def epfl(work, arm, lib, period, name, *, retiming=False):
    source = ROOT / "benchmarks/epfl" / f"{name}.v"
    rtl = source.read_text()
    top = re.search(r"\bmodule\s+(\w+)", rtl)[1]
    if arm == "yosys":
        yosys(work, "map", [f'read_verilog "{source}"', f"synth -top {top} -noabc -flatten",
                            f'abc -liberty "{LIB}"', "opt_clean", "write_verilog -noattr -noexpr output.v"])
        nl = read_mapped(work, work / "output.v", top, lib, "readback")
        stats = {}
    else:
        options = PowerOptions(True, True, True) if arm == "batch-a" else None
        if name == "priority":
            # The priority encoder's reconvergent cone is expensive in the
            # multi-start optimizer. Use one native mapping in both arms.
            nl, stats = techmap(elaborate(rtl, top), lib, name=top), {}
            if options is not None:
                nl, lib, _, _, stats = apply(nl, lib, Constraints(period=period, wire_model="liberty"), options)
        else:
            result = run_flow_rtl(rtl, top, lib, effort=1, fast=True, period=period,
                                  wire_model="liberty", power_options=options, retiming=retiming)
            nl, lib, stats = result["netlist"], result.get("output_library", lib), result.get("power_optimization", {})
        # The native frontend legalizes escaped scalar names. Recover the RTL
        # interface before passing the mapped netlist to an independent tool.
        names = {"esc_" + re.sub(r"[^A-Za-z0-9_]", "_", n): n for n in re.findall(r"\\([^\s]+)", rtl)}
        renamed = {n: names[n] for n in nl.inputs + nl.outputs if n in names}
        ref = lambda net: renamed.get(net, net)
        nl.inputs = [ref(n) for n in nl.inputs]
        nl.outputs = [ref(n) for n in nl.outputs]
        nl.aliases = {ref(out): ref(net) for out, net in nl.aliases.items()}
        for cell in nl.cells:
            cell.pins = {pin: ref(net) for pin, net in cell.pins.items()}
        (work / "output.v").write_text(bus_verilog(nl, lib, scalar_ports=True))
    status, log = yosys_lec([str(source)], top, nl, lib, scalar_ports=True)
    (work / "lec.log").write_text(log)
    if status != "EQUIVALENT":
        raise ValueError(f"{name} independent Yosys LEC returned {status}: {log}")
    return nl, lib, {"lec": status}, stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("design", choices=("picorv32", *sorted(p.stem for p in (ROOT / "benchmarks/epfl").glob("*.v"))))
    parser.add_argument("arm", choices=("v1", "batch-a", "yosys"))
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--sta", default="sta", help="OpenSTA executable or local wrapper command")
    parser.add_argument("--period", type=float, default=50.0)
    args = parser.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    lib = load_liberty(LIB)
    if args.design == "picorv32":
        nl, lib, proof, stats = pico(work, args.arm, lib, args.period)
    else:
        nl, lib, proof, stats = epfl(work, args.arm, lib, args.period, args.design)
    results = {**proof, "area_um2": nl.area(lib), "cells": len(nl.cells), "power_optimization": stats,
               "period_ns": args.period, "output_sha256": hashlib.sha256((work / "output.v").read_bytes()).hexdigest()}
    (work / "metrics.json").write_text(json.dumps(results, indent=2) + "\n")
    results.update(opensta(work, nl.name, args.period, nl.clock, args.sta))
    (work / "metrics.json").write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps(results))


if __name__ == "__main__":
    main()
