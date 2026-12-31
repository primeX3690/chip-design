#!/usr/bin/env python3
"""Compare EvoHDL and Yosys/ABC using public designs and a common PDK corner."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from benchmarks.industry_ppa_assets import (PDKS, SUITES, Design, discover_designs, fetch_missing,
                                           find_platform, liberty_parts, read_text, sha256, source_revisions,
                                           stage_platform)
from benchmarks.industry_ppa_netlist import (CONE, boundaries, cut_design, expand_reference, lint,
                                             model_signature, port_signature, proof_aig)
from evohdl.eda.aig import Aig
from evohdl.eda.bench_io import read_bench
from evohdl.eda.compare import tool_version
from evohdl.eda.flow import run_flow
from evohdl.eda.liberty import LibertyError, load_liberty, parse_liberty_text
from evohdl.eda.opt import balance, optimize, share_mux_decoders
from evohdl.eda.techmap import capacitance_aware_mapping_library, techmap
from verification.blif import read_blif, write_blif
from verification.cec_checker import _abc, verify_aigs


ABC = {
    "abc_liberty": None,
    "resyn2": ("strash; balance; rewrite; refactor; balance; rewrite; rewrite -z; balance; "
               "refactor -z; rewrite -z; balance; dch -f; map"),
    "dc2": "strash; dc2; dch -f; map",
}
RESYN2_RETRY = re.sub(r"(?:rewrite|refactor)(?: -z)?", r"\g<0> -l", ABC["resyn2"])
METRICS = ("cells", "area_um2", "delay_ns", "wns_ns", "power_uw", "peak_rss_mib", "seconds")


class FlowError(Exception):
    pass


def run_tool(command, cwd, log, timeout):
    """Measure aggregate RSS of the tool and descendants at 20 ms intervals."""
    start = time.monotonic()
    peak = 0
    try:
        with (cwd / log).open("w", encoding="utf-8") as output:
            process = subprocess.Popen(command, cwd=cwd, stdout=output, stderr=subprocess.STDOUT,
                                       start_new_session=os.name == "posix")
            root = psutil.Process(process.pid)
            try:
                while True:
                    try:
                        children = root.children(recursive=True)
                        peak = max(peak, sum(p.memory_info().rss for p in [root, *children] if p.is_running()))
                    except psutil.Error:
                        pass
                    if process.poll() is not None:
                        break
                    if time.monotonic() - start > timeout:
                        raise TimeoutError(f"timed out after {timeout:g}s")
                    time.sleep(.02)
            finally:
                if process.poll() is None:
                    if os.name == "posix":
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        for child in root.children(recursive=True):
                            try:
                                child.kill()
                            except psutil.Error:
                                pass
                        process.kill()
                    process.wait()
    except (OSError, TimeoutError) as exc:
        raise FlowError(f"{log}: {exc}") from exc
    if process.returncode:
        tail = (cwd / log).read_text(encoding="utf-8", errors="replace").strip().splitlines()[-5:]
        raise FlowError(f"{log} exited {process.returncode}: {' '.join(tail)[-500:]}")
    return {"seconds": round(time.monotonic() - start, 3), "peak_rss_mib": round(peak / 2**20, 2)}


def quote(path):
    return '"' + str(path).replace("\\", "/").replace('"', '\\"') + '"'


def yosys(args, work, label, commands):
    (work / f"{label}.ys").write_text("\n".join(commands) + "\n", encoding="utf-8")
    plugin = ["-m", args.slang_plugin] if args.slang_plugin and commands[0].startswith("read_slang ") else []
    return run_tool([args.yosys, *plugin, "-Q", "-T", "-s", f"{label}.ys"], work, f"{label}.log", args.timeout)


def read_module(path, top):
    return json.loads(path.read_text(encoding="utf-8"))["modules"][top]


def put_module(path, top, module):
    path.write_text(json.dumps({"modules": {top: module}}), encoding="utf-8")


def bench_verilog(path, top, clock):
    aig = read_bench(read_text(path))
    pins = {0: "1'b0"}
    for name, lit in aig.inputs:
        pins[lit >> 1] = f"\\{name} "
    for latch in aig.latches:
        pins[latch["q"] >> 1] = f"q{latch['q'] >> 1}"

    def literal(lit):
        return ("~" if lit & 1 else "") + pins[lit >> 1]

    inputs = [pins[lit >> 1] for _, lit in aig.inputs]
    if aig.latches and clock not in {name for name, _ in aig.inputs}:
        inputs.append(clock)
    output_names = {name: f"\\{name} " for name, _ in aig.outputs}
    declarations = [f"input {name}" for name in inputs] + [f"output {name}" for name in output_names.values()]
    lines = [f"module {top}({', '.join(declarations)});"]
    for latch in aig.latches:
        lines.append(f"  reg {pins[latch['q'] >> 1]};")
    for i, kind in enumerate(aig.kind):
        if kind == "a":
            pins[i] = f"and_node_{i}"
            lines.append(f"  wire {pins[i]} = {literal(aig.f0[i])} & {literal(aig.f1[i])};")
    for latch in aig.latches:
        lines.append(f"  always @(posedge {clock}) {pins[latch['q'] >> 1]} <= {literal(latch['next'])};")
    lines.extend(f"  assign {output_names[name]} = {literal(lit)};" for name, lit in aig.outputs)
    return "\n".join([*lines, "endmodule", ""])


def stage_latches(library, work):
    """Generate techmap cells for simple transparent latches from Liberty semantics."""
    _, _, groups = liberty_parts(read_text(work / "corner.lib"))
    selected = {}
    for key, _, text in groups:
        if key[0] != "cell" or not re.search(r"\blatch\s*\(", text):
            continue
        cell = parse_liberty_text("library(stage) {" + text + "}").children[0]
        latch = next(group for group in cell.children if group.kind == "latch")
        model = library.cells[cell.args[0]]
        model.is_ff = True
        model.ff_clocked_on = latch.attrs.get("enable")
        if any(cell.attrs.get(attr) == "true" for attr in ("is_isolation_cell", "is_level_shifter", "dont_use")):
            continue
        if {"clear", "preset"} & latch.attrs.keys():
            continue
        enable = re.fullmatch(r"(!?)(\w+)", latch.attrs.get("enable", ""))
        data = latch.attrs.get("data_in")
        if not enable or set(model.input_pins) != {enable[2], data}:
            continue
        output = next((p.args[0] for p in cell.children
                       if p.kind == "pin" and p.attrs.get("function") == latch.args[0]
                       and p.args[0] in model.output_pins), None)
        if output:
            option = (model.area, model.name, data, enable[2], output)
            polarity = "N" if enable[1] else "P"
            selected[polarity] = min(option, selected.get(polarity, option))
    if not selected:
        return False
    lines = []
    for polarity, (_, name, data, enable, output) in sorted(selected.items()):
        lines.extend((f"module \\$_DLATCH_{polarity}_ (input D, E, output Q);",
                      f"  {name} _TECHMAP_REPLACE_ (.{data}(D), .{enable}(E), .{output}(Q));", "endmodule"))
    (work / "latches.v").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return True


def prepare(args, design, lib, work):
    top = design.top
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", top) or top == CONE:
        raise ValueError(f"invalid or reserved top name {top!r}")
    sources = design.files
    includes = " ".join(f"-I{quote(p.resolve())}" for p in design.includes)
    if len(design.files) == 1 and design.files[0].suffix == ".bench":
        (work / "input.v").write_text(bench_verilog(design.files[0], top, (design.clocks or ("CK",))[0]),
                                     encoding="utf-8")
        read = "read_verilog input.v"
    elif len(design.files) == 1 and design.files[0].suffix == ".blif":
        read = f"read_blif {quote(sources[0].resolve())}"
    elif design.frontend == "slang":
        if top == "ibex_top":
            # Keep the upstream lint sink a net assignment for read_slang.
            for source in sources:
                if source.name == "ibex_top.sv":
                    staged = work / source.name
                    staged.write_text(read_text(source).replace("logic unused_scramble_inputs =",
                                                               "wire unused_scramble_inputs ="), encoding="utf-8")
                    sources = tuple(staged if path == source else path for path in sources)
                    break
        # Slang reads shell-style path quoting from its own command file.
        files = [*(f"-I {quote(p.resolve())}" for p in design.includes), *(quote(p.resolve()) for p in sources)]
        (work / "sources.f").write_text("\n".join(files) + "\n", encoding="utf-8")
        read = f"read_slang --top {top} -D SYNTHESIS -F sources.f"
    elif design.frontend == "verilog":
        files = " ".join(quote(p.resolve()) for p in sources)
        read = f"read_verilog -sv {includes} {files}"
    else:
        raise ValueError(f"unknown frontend {design.frontend}")
    latch_commands = ["techmap -map ../latches.v"] if (work.parent / "latches.v").is_file() else []
    yosys(args, work, "prepare", [read, f"hierarchy -check -top {top}", f"synth -flatten -noabc -top {top}",
                                   "delete t:$print t:$scopeinfo", "dfflibmap -liberty ../corner.lib",
                                   *latch_commands, "opt_clean",
                                   "setundef -zero",
                                   "write_json reference.json"])
    module = read_module(work / "reference.json", top)
    cells = module["cells"]
    state_names = [name for name, cell in sorted(cells.items())
                   if cell["type"] in lib.cells and lib.cells[cell["type"]].is_ff]
    for i, name in enumerate(state_names):
        stable = f"evohdl_state_{i}"
        if stable in cells:
            raise ValueError(f"reserved state instance name {stable}")
        cells[stable] = cells.pop(name)
    boundary = boundaries(module, lib)
    if boundary.state_init:
        raise ValueError("explicit register initialization requires a physical initialization model")
    cone, wrapper = cut_design(module, boundary)
    put_module(work / "wrapper.json", top, wrapper)
    has_logic = any(p["direction"] == "output" for p in cone["ports"].values())
    if has_logic:
        put_module(work / "cone.json", CONE, cone)
        yosys(args, work, "cut", ["read_json cone.json", f"hierarchy -check -top {CONE}",
                                   "check -assert", "write_blif cone.blif"])
        reference = read_blif((work / "cone.blif").read_text(encoding="utf-8"))
        if reference.latches:
            raise ValueError("unmapped state in the combinational cut")
        reference.inputs.sort(key=lambda pair: int(pair[0][1:]))
    else:
        reference = Aig()
        for name in cone["ports"]:
            reference.new_input(name)
    return module, boundary, has_logic, expand_reference(reference, cone, boundary)


def map_evohdl(source, liberty, output, effort, period, shared_muxes="0"):
    aig = read_blif(Path(source).read_text(encoding="utf-8"))
    lib = load_liberty(liberty)
    use_shared_muxes = shared_muxes == "1"
    if int(effort) == 1 and (aig.num_ands() > 10_000 or len(aig.inputs) > 800):
        # Keep large cut partitions in the deterministic, single-pass area flow.
        netlist = techmap(balance(aig), lib, objective="area", name=CONE)
        if use_shared_muxes and aig.num_ands() <= 250_000:
            decoded = share_mux_decoders(aig)
            if decoded is not aig:
                cost_library = capacitance_aware_mapping_library(lib)
                alternative = techmap(optimize(decoded, effort=2, rounds=2), cost_library, objective="area", name=CONE)
                if alternative.area(lib) < netlist.area(lib):
                    netlist = alternative
    else:
        result = run_flow(aig, lib, name=CONE, effort=int(effort), period=float(period), fast=True, remap_chains=0,
                          conflict_limit=64, triple_win=use_shared_muxes)
        if result["verified"] == "NOT_EQUIVALENT":
            raise ValueError("EvoHDL mapping failed its internal equivalence check")
        netlist = result["netlist"]
    Path(output).write_text(netlist.to_verilog(lib), encoding="utf-8")


def map_and_emit(args, work, top, flavor, has_logic):
    mapped = f"{flavor}-cone.v"
    costs = {"seconds": 0.0, "peak_rss_mib": 0.0}
    if has_logic and flavor == "evohdl":
        costs = run_tool([sys.executable, str(Path(__file__).resolve()), "--map-cone", "cone.blif", "../corner.lib",
                          mapped, str(args.effort), str(args.period), str(int(getattr(args, "shared_muxes", False)))],
                         work, "evohdl-map.log", args.timeout)
    elif has_logic:
        script = ABC[flavor]
        abc_command = f"abc -exe {quote(args.abc)} -liberty ../corner.lib"
        options = ""
        if script:
            filename = f"{flavor}.abc"
            (work / filename).write_text(script.replace("; ", "\n") + "\n", encoding="utf-8")
            options = f" -script {filename}"
        commands = [
            "read_json cone.json", f"{abc_command}{options}", "clean",
            f"write_verilog -noattr -noexpr -norename {mapped}",
        ]
        try:
            costs = yosys(args, work, f"{flavor}-map", commands)
        except FlowError as exc:
            if flavor != "resyn2" or "return code 134" not in str(exc):
                raise
            # Some ABC versions abort during refactor's reverse-level update.
            retry = "resyn2-no-levels.abc"
            (work / retry).write_text(RESYN2_RETRY.replace("; ", "\n") + "\n", encoding="utf-8")
            commands[1] = f"{abc_command} -script {retry}"
            costs = yosys(args, work, "resyn2-no-levels-map", commands)
            costs["recipe"] = "resyn2 with -l on rewrite/refactor"
    read = [f"read_verilog {mapped}"] if has_logic else []
    yosys(args, work, f"{flavor}-emit", ["read_liberty -lib -ignore_miss_func ../corner.lib", "read_json wrapper.json",
                                       *read, f"hierarchy -check -top {top}", "flatten", "clean -purge", "check -assert",
                                       f"write_verilog -noattr -noexpr -norename {flavor}.v"])
    yosys(args, work, f"{flavor}-lint", ["read_liberty -lib -ignore_miss_func ../corner.lib",
                                       f"read_verilog {flavor}.v", f"hierarchy -check -top {top}", "check -assert",
                                       f"write_json {flavor}.json"])
    return costs


def prove(args, work, flavor, reference, before, after, emitted):
    if port_signature(before) != port_signature(emitted):
        raise ValueError("emitted top port signature differs")
    boundary, candidate = after
    if list(boundary.sources) != list(candidate.sources) or list(boundary.sinks) != list(candidate.sinks):
        raise ValueError("emitted cut-point terminal signature differs")
    if (boundary.signature, boundary.state_init) != (candidate.signature, candidate.state_init):
        raise ValueError("state cell signature or initialization changed")
    gate_aig = proof_aig(emitted, args.library, candidate)
    gate_aig.inputs = [(f"i{i}", lit) for i, (_, lit) in enumerate(gate_aig.inputs)]
    verdict = None
    if args.have_abc:
        try:
            verdict = _abc(write_blif(reference), write_blif(gate_aig), "top", "blif", args.timeout, args.abc)
        except (OSError, subprocess.TimeoutExpired):
            pass
    if verdict is None or verdict.status == "UNKNOWN":
        verdict = verify_aigs(reference, gate_aig, conflicts=args.conflicts)
    evidence = {"lec": {"PASS": "EQUIVALENT", "FAIL": "NOT_EQUIVALENT"}.get(verdict.status, "UNKNOWN"),
                "proof_engine": verdict.engine, "proof_detail": verdict.detail,
                "cut_inputs": len(reference.inputs), "cut_outputs": len(reference.outputs),
                "state_cells": len(boundary.state), "clocks": list(boundary.clocks),
                "reference_sha256": model_signature(reference),
                "netlist_sha256": sha256(work / f"{flavor}.v")}
    (work / f"{flavor}-proof.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    return evidence


def physical_macros(work, lefs):
    macros = {}
    for filename in lefs:
        text = (work / filename).read_text(encoding="utf-8")
        for match in re.finditer(r"(?ms)^[ \t]*MACRO\s+(\S+)\s+(.*?)^[ \t]*END[ \t]+\1[ \t]*$", text):
            name, body = match.groups()
            size = re.search(r"\bSIZE\s+([\d.]+)\s+BY\s+([\d.]+)", body)
            if size is None:
                raise ValueError(f"LEF macro {name} lacks dimensions")
            pins = frozenset(re.findall(r"(?m)^[ \t]*PIN\s+(\S+)", body))
            macro = float(size[1]) * float(size[2]), pins
            if name in macros and macros[name] != macro:
                raise ValueError(f"conflicting LEF macro definitions for {name}")
            macros[name] = macro
    return macros


def openroad_measure(args, design, work, flavor, lefs, clocks):
    if not lefs or not (args.openroad_image or shutil.which(args.openroad)):
        return {"openroad": "SKIPPED", "physical_detail": "OpenROAD and technology/macro LEFs are required"}
    clock_ports = " ".join("{" + name + "}" for name in clocks)
    if any(re.search(r"[{}\r\n]", name) for name in clocks):
        raise FlowError("unsupported Tcl clock-port name")
    get_clocks = f"[get_ports [list {clock_ports}]]" if clocks else "{}"
    lines = [*(f"read_lef ../{p}" for p in lefs), "read_liberty ../corner.lib",
             "set_cmd_units -time ns -capacitance pF", f"read_verilog {flavor}.v", f"link_design {design.top}",
             f"set clock_ports {get_clocks}", "set clk_list {}",
             f'if {{[llength $clock_ports] != {len(clocks)}}} {{error "clock port resolution differs"}}',
             f"if {{[llength $clock_ports] == 0}} {{create_clock -name bench -period {args.period}}}",
             f"foreach port $clock_ports {{create_clock -name clk_[llength $clk_list] -period {args.period} $port; lappend clk_list $port}}",
             "set data_inputs {}",
             "foreach port [all_inputs] {if {[lsearch -exact $clock_ports $port] < 0} {lappend data_inputs $port}}",
             "set ref_clock [lindex [all_clocks] 0]",
             "if {[llength $data_inputs] != 0} {set_input_delay -clock $ref_clock 0 $data_inputs}",
             "if {[llength [all_outputs]] != 0} {set_output_delay -clock $ref_clock 0 [all_outputs]}",
             "report_checks -path_delay max -digits 6", "report_worst_slack -max -digits 6",
             "report_power -digits 6", "puts EVOHDL_LINK_OK", "exit"]
    filename = f"{flavor}-openroad.tcl"
    (work / filename).write_text("\n".join(lines) + "\n", encoding="utf-8")
    command = [args.openroad, "-exit", filename]
    if args.openroad_image:
        command = ["docker", "run", "--rm", "--pull=never", "--network=none", "-v", f"{work.parent}:/bench",
                   "-w", f"/bench/{work.name}", "--entrypoint", "openroad", args.openroad_image, "-exit", filename]
    log = f"{flavor}-openroad.log"
    log_path = work / log
    try:
        run_tool(command, work, log, args.timeout)
        output = log_path.read_text(encoding="utf-8")
        if "EVOHDL_LINK_OK" not in output or re.search(
            r"(?im)^\s*(?:\[ERROR\]|error:)|black box|module .*? not found|pin .*? not found", output
        ):
            raise FlowError(f"OpenROAD reported a physical link error in {log}")
    except FlowError as exc:
        return {"openroad": "FAILED", "physical_detail": str(exc)}
    delay = re.search(r"(?m)^\s*(-?[\d.]+)\s+data arrival time", output)
    wns = re.search(r"worst slack\s+(?:max\s+)?(-?[\d.]+)", output)
    power = re.search(r"(?m)^Total\s+[-+\d.eE]+\s+[-+\d.eE]+\s+[-+\d.eE]+\s+([-+\d.eE]+)", output)
    return {"openroad": "PASS", "delay_ns": float(delay[1]) if delay else None,
            "wns_ns": float(wns[1]) if wns else None, "power_uw": float(power[1]) * 1e6 if power else None}


def comparison_rows(args, design, platform, detail="", status="SKIPPED"):
    row = {"design": design.name, "suite": design.suite, "pdk": platform.name, "corner": platform.corner,
           "period_ns": args.period, "status": status, "detail": detail}
    return [{**row, "baseline": recipe} for recipe in args.abc_script]


def arm_failed(result):
    return bool(result.get("error")) or result.get("openroad") == "FAILED" or result.get("lec") != "EQUIVALENT"


def run_design(args, design, platform, work, lefs, macros):
    missing = [str(p) for p in design.files if not p.is_file()]
    if design.issue or missing:
        return comparison_rows(args, design, platform, design.issue or f"missing sources: {', '.join(missing)}")
    if design.frontend == "slang" and not args.have_slang:
        return comparison_rows(args, design, platform,
                               "Yosys read_slang unavailable. Set --slang-plugin or supply an elaborated netlist.")
    work.mkdir()
    try:
        lib = args.library
        original, boundary, has_logic, reference = prepare(args, design, lib, work)
    except Exception as exc:
        return comparison_rows(args, design, platform, f"prepare: {exc}", status="FAILED")
    results = {}
    flavors = ("evohdl", *args.abc_script) if args.have_abc else ("evohdl",)
    for flavor in flavors:
        result = {}
        try:
            result.update(map_and_emit(args, work, design.top, flavor, has_logic))
            emitted = read_module(work / f"{flavor}.json", design.top)
            physical = boundaries(emitted, lib, mapped=True)
            lint(emitted, lib)
            result["lint"] = "PASS"
            result.update(prove(args, work, flavor, reference, original, (boundary, physical), emitted))
            cells = [c["type"] for c in emitted["cells"].values()]
            result["cells"] = len(cells)
            if lefs:
                unknown = sorted(set(cells) - macros.keys())
                if unknown:
                    raise FlowError(f"cells without LEF abstracts: {', '.join(unknown[:6])}")
                for cell in emitted["cells"].values():
                    unbound = cell["connections"].keys() - macros[cell["type"]][1]
                    if unbound:
                        raise FlowError(f"LEF macro {cell['type']} lacks pins {', '.join(sorted(unbound))}")
                result["area_um2"] = round(sum(macros[name][0] for name in cells), 7)
            elif platform.name == "SKY130":
                result["area_um2"] = round(sum(lib.cells[name].area for name in cells), 7)
            result.update(openroad_measure(args, design, work, flavor, lefs, design.clocks or boundary.clocks))
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"
        results[flavor] = result
    rows = comparison_rows(args, design, platform)
    for candidate in rows:
        evo, base = results["evohdl"], results.get(candidate["baseline"], {})
        if base.get("recipe"):
            candidate["abc_recovery_recipe"] = base["recipe"]
        for prefix, item in (("evohdl", evo), ("abc", base)):
            candidate.update({f"{prefix}_{key}": item.get(key) for key in
                              (*METRICS, "lec", "lint", "openroad", "proof_engine", "netlist_sha256")})
        candidate.update({f"{key}_delta_pct": delta(evo.get(key), base.get(key)) for key in
                          ("area_um2", "delay_ns", "wns_ns", "power_uw")})
        errors = [item.get("error") or item.get("physical_detail") for item in (evo, base)]
        if not args.have_abc:
            errors.append(f"ABC executable unavailable: {args.abc}")
        candidate["detail"] = " | ".join(dict.fromkeys(e for e in errors if e))
        if arm_failed(evo) or (args.have_abc and arm_failed(base)):
            candidate["status"] = "FAILED"
        elif args.have_abc:
            complete = all(item.get("openroad") == "PASS" and all(item.get(metric) is not None
                           for metric in ("delay_ns", "wns_ns", "power_uw")) for item in (evo, base))
            candidate["status"] = "PASS" if complete else "PARTIAL"
        candidate.update(state_cells=len(boundary.state), clock_domains=len(design.clocks or boundary.clocks),
                         reference_sha256=model_signature(reference))
    return rows


def delta(value, baseline):
    return round(100 * (value - baseline) / abs(baseline), 4) if value is not None and baseline else None


def write_reports(output, rows, inputs=None):
    output.mkdir(parents=True, exist_ok=True)
    rows = [dict(row) for row in rows]
    for row in rows:
        for prefix in ("evohdl", "abc"):
            mib = row.get(f"{prefix}_peak_rss_mib")
            row[f"{prefix}_peak_rss_mb"] = round(mib * 2**20 / 10**6, 2) if mib is not None else None
    fields = ["design", "suite", "pdk", "corner", "baseline", "status", "detail", "period_ns", "state_cells",
              "clock_domains", "source_sha256", "pdk_sha256", "reference_sha256", "abc_recovery_recipe"]
    fields += [f"{prefix}_{m}" for prefix in ("evohdl", "abc") for m in
               (*METRICS, "lec", "lint", "openroad", "proof_engine", "netlist_sha256")]
    fields += [f"{m}_delta_pct" for m in ("area_um2", "delay_ns", "wns_ns", "power_uw")]
    fields += ["evohdl_peak_rss_mb", "abc_peak_rss_mb"]
    with (output / "industry_ppa_comparison.csv").open("w", encoding="utf-8", newline="") as f:
        out = csv.DictWriter(f, fieldnames=fields)
        out.writeheader()
        out.writerows(rows)
    lines = ["# Industry PPA comparison", "",
             "The flows share the same normalized RTL and Liberty corner. Area uses LEF dimensions when present.",
             "OpenROAD measures timing and power before placement. Positive WNS deltas indicate improved slack.",
             "Deltas use (EvoHDL − ABC) / |ABC|, expressed as percentages. A zero baseline leaves the delta blank.",
             "The LEC scope covers top-level outputs and all fixed state-cell inputs over shared cut points.",
             "Runtime and peak RSS cover mapping. RSS is the sampled sum of the mapper and its child processes.",
             "The summary uses decimal MB for peak RSS. The CSV includes both MB and MiB.",
             "At effort 1, EvoHDL balances and maps once when a cone exceeds 10,000 ANDs or 800 inputs.",
             "Smaller cones use the fast area profile with a single remapping chain.",
             "Yosys resolves explicit undefined bits to zero in the shared reference.",
             "Blank metrics indicate unavailable readings. The CSV includes diagnostics and proof status."]
    if inputs:
        lines.extend(("", f"Tools used were {inputs['yosys']}, {inputs['abc_version']}, and OpenROAD `{inputs['openroad']}`."))
    lines.extend(("", "| Design | PDK | Corner | ABC flow | Cells | Area µm² (Δ%) | Delay ns (Δ%) | WNS ns (Δ%) | Power µW | Peak RSS MB | Seconds | LEC | Status |",
                  "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|"))
    for row in rows:
        pairs = []
        for metric in METRICS + ("lec",):
            column = "peak_rss_mb" if metric == "peak_rss_mib" else metric
            pair = " / ".join(format_metric(row.get(f"{prefix}_{column}")) for prefix in ("evohdl", "abc"))
            if (change := row.get(f"{metric}_delta_pct")) is not None and metric != "power_uw":
                pair += f" ({change:+.2f}%)"
            pairs.append(pair)
        lines.append("| " + " | ".join(str(value).replace("|", "\\|") for value in
                                      (row["design"], row["pdk"], row["corner"], row["baseline"], *pairs, row["status"])) + " |")
    lines.extend(("", "Metric pairs are ordered EvoHDL / ABC. The `abc_liberty` baseline uses the default Yosys `abc -liberty` script.",
                  "Both resyn2 and dc2 use the same final choice and mapping passes."))
    retried = [r for r in rows if r.get("abc_recovery_recipe")]
    if retried:
        lines.extend(("", "## ABC recovery runs", "",
                      "ABC retried the rows below with `-l` on the resyn2 rewrite and refactor passes after an abort.",
                      "The metrics cover the successful run. The original and recovery logs are retained.", ""))
        lines.extend(f"- {row['pdk']} / {row['design']}" for row in retried)
    problems = [r for r in rows if r["status"] != "PASS"]
    if problems:
        lines.extend(("", "## Diagnostics", ""))
        for row in problems:
            detail = " ".join(row.get("detail", "").split()) or "A proof or PPA reading is unavailable."
            lines.append(f"- {row['pdk']} / {row['design']} / {row.get('baseline', '—')} ({row['status']}). {detail}")
    if inputs and inputs.get("revisions"):
        lines.extend(("", "## Input revisions", "", "The CSV records the exact source, PDK and netlist hashes.", ""))
        lines.extend(f"- {name} `{revision}`" for name, revision in inputs["revisions"].items())
    (output / "INDUSTRY_PPA_REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def format_metric(value):
    if value is None:
        return "—"
    return f"{value:.6g}" if isinstance(value, float) else str(value)


def digest_inputs(entries):
    return hashlib.sha256("".join(entries.values()).encode("ascii")).hexdigest() if entries else None


def abc_version(executable):
    if shutil.which(executable):
        try:
            result = subprocess.run([executable, "-c", "version"], capture_output=True, text=True, timeout=15)
            return next(line.strip() for line in result.stdout.splitlines() if "ABC" in line and "compiled" in line)
        except (OSError, StopIteration, subprocess.TimeoutExpired):
            return "ABC (version unavailable)"
    return "ABC (unavailable)"


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "--map-cone":
        map_evohdl(*argv[1:])
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bench-dir", type=Path, default=ROOT / "benchmarks/external")
    parser.add_argument("--pdk-dir", type=Path, default=ROOT / "pdk")
    parser.add_argument("--manifest", type=Path, help="JSON design manifest with ordered source lists")
    parser.add_argument("--suite", choices=SUITES, nargs="+", default=SUITES)
    parser.add_argument("--pdk", choices=PDKS, nargs="+", default=PDKS)
    parser.add_argument("--only", nargs="+", help="Run selected design names")
    parser.add_argument("--fetch", action="store_true", help="Fetch public sources and missing PDK assets")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "benchmarks/reports")
    parser.add_argument("--work-dir", type=Path, default=ROOT / "build/industry_ppa")
    parser.add_argument("--abc-script", nargs="+", choices=ABC, default=tuple(ABC))
    parser.add_argument("--yosys", default="yosys")
    parser.add_argument("--slang-plugin", help="Yosys plugin name or .so for read_slang")
    parser.add_argument("--abc", default=shutil.which("yosys-abc") or "abc")
    parser.add_argument("--openroad", default="openroad")
    parser.add_argument("--openroad-image", help="Run OpenROAD in this locally available Docker image")
    parser.add_argument("--period", type=float, default=10)
    parser.add_argument("--effort", type=int, choices=(1, 2), default=1)
    parser.add_argument("--conflicts", type=int, default=200_000, help="Native LEC conflict limit if ABC is inconclusive")
    parser.add_argument("--timeout", type=float, default=600)
    args = parser.parse_args(argv)
    if not all(math.isfinite(n) and n > 0 for n in (args.period, args.timeout, args.conflicts)):
        parser.error("period, timeout and conflict limit must be positive and finite")
    args.bench_dir = args.bench_dir.resolve()
    args.pdk_dir = args.pdk_dir.resolve()
    args.abc_script = tuple(dict.fromkeys(args.abc_script))
    for name in ("yosys", "abc", "openroad"):
        if executable := shutil.which(getattr(args, name)):
            setattr(args, name, str(Path(executable).resolve()))
    args.have_yosys = shutil.which(args.yosys) is not None
    args.have_abc = shutil.which(args.abc) is not None
    if args.fetch:
        for message in fetch_missing(args.bench_dir, args.pdk_dir, args.suite, args.pdk):
            print(f"Fetch unavailable: {message}", file=sys.stderr)
    designs = discover_designs(args.bench_dir, args.suite, args.manifest)
    if args.only:
        for name in args.only:
            if name not in designs and "iscas89" in args.suite and re.fullmatch(r"s[0-9]+", name):
                designs[name] = Design(name, "iscas89", name, (), issue="ISCAS-89 source absent")
        if unknown := sorted(set(args.only) - designs.keys()):
            parser.error("unknown designs: " + ", ".join(unknown))
        designs = {name: designs[name] for name in dict.fromkeys(args.only)}
    if not designs:
        parser.error("no benchmark designs selected")
    if invalid := [name for name in designs if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name)]:
        parser.error(f"invalid design names: {invalid}")
    args.have_slang = False
    if args.have_yosys and any(d.frontend == "slang" for d in designs.values()):
        plugin = ["-m", args.slang_plugin] if args.slang_plugin else []
        try:
            result = subprocess.run([args.yosys, *plugin, "-Q", "-T", "-p", "help read_slang"],
                                    capture_output=True, text=True, timeout=15)
            args.have_slang = result.returncode == 0 and "No such command" not in result.stdout
        except (OSError, subprocess.TimeoutExpired):
            pass
    args.work_dir.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="run-", dir=args.work_dir.resolve()))
    inputs = {"argv": argv, "yosys": tool_version(args.yosys), "abc": args.abc,
              "abc_version": abc_version(args.abc),
              "abc_scripts": {name: ABC[name] for name in args.abc_script},
              "resyn2_recovery_script": RESYN2_RETRY,
              "openroad": args.openroad_image or tool_version(args.openroad, "-version"),
              "revisions": source_revisions(args.bench_dir, args.pdk_dir),
              "designs": {}, "pdks": {}}
    for name, design in designs.items():
        includes = sorted({path for directory in design.includes for path in directory.rglob("*")
                           if path.suffix in (".v", ".sv", ".vh", ".svh") and path.is_file()})
        inputs["designs"][name] = {str(path): sha256(path) for path in (*design.files, *includes) if path.is_file()}
    rows = []
    for name in dict.fromkeys(args.pdk):
        platform = find_platform(args.pdk_dir, name)
        inputs["pdks"][name] = {str(path): sha256(path) for path in (*platform.liberty, *platform.lef)}
        work = run / name
        setup_issue = None
        if not platform.liberty:
            setup_issue = (f"missing {platform.corner} Liberty files under {args.pdk_dir}", "SKIPPED")
        elif not args.have_yosys:
            setup_issue = (f"Yosys executable unavailable: {args.yosys}", "SKIPPED")
        else:
            try:
                work.mkdir()
                lefs = stage_platform(platform, work)
                args.library = load_liberty(work / "corner.lib")
                stage_latches(args.library, work)
                macros = physical_macros(work, lefs)
            except (ValueError, OSError, IndexError, LibertyError) as exc:
                setup_issue = (str(exc), "SKIPPED" if isinstance(exc, FileNotFoundError) else "FAILED")
        for design in designs.values():
            if setup_issue:
                results = comparison_rows(args, design, platform, *setup_issue)
            else:
                results = run_design(args, design, platform, work / design.name, lefs, macros)
            for result in results:
                result["source_sha256"] = digest_inputs(inputs["designs"][design.name])
                result["pdk_sha256"] = digest_inputs(inputs["pdks"][name])
            rows.extend(results)
            print(f"{name}/{design.name}: " + ", ".join(r["status"] for r in results), flush=True)
            write_reports(args.out_dir, rows, inputs)
    write_reports(args.out_dir, rows, inputs)
    (run / "inputs.json").write_text(json.dumps(inputs, indent=2) + "\n", encoding="utf-8")
    print(f"Reproduction files: {run}")
    return int(any(row["status"] == "FAILED" for row in rows))


if __name__ == "__main__":
    sys.exit(main())
