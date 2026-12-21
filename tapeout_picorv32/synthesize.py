"""Technology-map RTL with the existing EvoHDL state cut-point frontend."""

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import psutil

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

from benchmarks.industry_ppa_assets import Design, sha256
from benchmarks.industry_ppa_netlist import boundaries, cut_design, expand_reference, lint, port_signature, proof_aig
from benchmarks.run_industry_ppa import (map_and_emit, prepare, prove, read_module,
                                         stage_latches, yosys)
from evohdl.eda.liberty import load_liberty

LIB = ROOT / "libs/sky130_fd_sc_hd__tt_025C_1v80.lib"
PERIOD = 50.0


def write_json(path, data):
    pending = path.with_name(path.name + ".pending")
    pending.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    pending.replace(path)


def monitor(command, cwd, label, timeout, case_limit_mib=2600, child_stack=None, guest_reserve_mib=384, disk_path=None):
    """Track the Linux process tree and stop it before exhausting guest RAM."""
    start = time.monotonic()
    peak_rss = 0
    min_available = psutil.virtual_memory().available
    cpu = {}
    descendants = {}
    reason = ""
    next_disk_sample = start
    log = cwd / f"{label}.monitor.log"
    def set_stack():
        import resource
        limit = child_stack * 2**20
        soft, hard = resource.getrlimit(resource.RLIMIT_STACK)
        if soft != resource.RLIM_INFINITY and soft < limit:
            resource.setrlimit(resource.RLIMIT_STACK, (limit, hard))

    with log.open("w", encoding="utf-8") as out:
        process = subprocess.Popen(command, cwd=cwd, stdout=out, stderr=subprocess.STDOUT,
                                   start_new_session=True, preexec_fn=set_stack if child_stack else None)
        root = psutil.Process(process.pid)
        try:
            while True:
                rss = 0
                try:
                    members = [root, *root.children(recursive=True)]
                except psutil.NoSuchProcess:
                    members = []
                for member in members:
                    try:
                        with member.oneshot():
                            rss += member.memory_info().rss
                            times = member.cpu_times()
                            cpu[member.pid, member.create_time()] = times.user + times.system
                            if member.pid != process.pid:
                                descendants[member.pid] = member
                    except psutil.NoSuchProcess:
                        continue
                available = psutil.virtual_memory().available
                min_available = min(min_available, available)
                peak_rss = max(peak_rss, rss)
                if process.poll() is not None:
                    break
                if rss >= case_limit_mib * 2**20 or available < guest_reserve_mib * 2**20:
                    reason = "MEMORY_LIMIT"
                    break
                now = time.monotonic()
                if now >= next_disk_sample:
                    if shutil.disk_usage(disk_path or cwd).free < 256 * 2**20:
                        reason = "DISK_LIMIT"
                        break
                    next_disk_sample = now + 1
                if now - start > timeout:
                    reason = "TIMEOUT"
                    break
                time.sleep(0.05)
        finally:
            if process.poll() is None:
                for member in descendants.values():
                    try:
                        member.kill()
                    except psutil.NoSuchProcess:
                        continue
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.wait()
    return {"wall_s": round(time.monotonic() - start, 3), "cpu_s_sampled": round(sum(cpu.values()), 3),
            "peak_rss_mb": round(peak_rss / 10**6, 3), "guest_min_available_mb": round(min_available / 10**6, 3),
            "status": reason or ("PASS" if process.returncode == 0 else "ERROR"), "returncode": process.returncode}


def measure(work, flavor, design, period):
    clock = " ".join("{" + c + "}" for c in design.clocks)
    liberty = work / "sta_corner.lib"
    if not liberty.exists():
        try:
            os.link(LIB, liberty)
        except OSError:
            shutil.copyfile(LIB, liberty)
    script = [f"read_liberty {liberty.name}", f"read_verilog {flavor}.v", f"link_design {design.top}",
              f"set clock_ports [get_ports -quiet [list {clock}]]" if clock else "set clock_ports {}",
              f"if {{[llength $clock_ports] == 0}} {{create_clock -name bench -period {period}}}",
              f"foreach port $clock_ports {{create_clock -name clk_[llength [all_clocks]] -period {period} $port}}",
              "set ref_clock [lindex [all_clocks] 0]", "set data_inputs {}",
              "foreach port [all_inputs] {if {[lsearch -exact $clock_ports $port] < 0} {lappend data_inputs $port}}",
              "set_input_delay -clock $ref_clock 0 $data_inputs", "set_input_transition 0.05 $data_inputs",
              "set_output_delay -clock $ref_clock 0 [all_outputs]", "set_load 0.01 [all_outputs]",
              "set_power_activity -input -activity 0.1 -duty 0.5", "report_checks -path_delay max -digits 8",
              "report_worst_slack -max -digits 8", "report_wns -digits 8", "report_power -digits 8",
              "puts STA_DONE", "exit"]
    path = work / f"{flavor}.tcl"
    path.write_text("\n".join(script) + "\n", encoding="utf-8")
    result = monitor(["sta", "-exit", path.name], work, f"{flavor}-sta", 120)
    output = (work / f"{flavor}-sta.monitor.log").read_text(errors="replace")
    if result["status"] != "PASS" or "STA_DONE" not in output or re.search(r"(?im)^\s*error:", output):
        raise RuntimeError(f"OpenSTA failed, see {flavor}-sta.monitor.log")
    number = r"([-+\d.eE]+)"
    def metric(pattern):
        match = re.search(pattern, output, re.MULTILINE)
        return float(match[1]) if match else None

    power = metric(r"^Total\s+[-+\d.eE]+\s+[-+\d.eE]+\s+[-+\d.eE]+\s+" + number)
    return {"critical_path_ns": metric(r"^\s*" + number + r"\s+data arrival time"),
            "worst_slack_ns": metric(r"^worst slack\s+(?:max\s+)?" + number),
            "wns_ns": metric(r"^wns\s+(?:max\s+)?" + number), "power_mw": power * 1000 if power is not None else None}


def synth(work, top, sources, clock, flavor, mapper=None, prepare_design=prepare, tool_timeout=300,
          emitted_netlist=None):
    lib = load_liberty(LIB)
    args = SimpleNamespace(yosys=shutil.which("yosys"), abc=shutil.which("yosys-abc") or shutil.which("abc"),
                           slang_plugin=None, timeout=tool_timeout, effort=1, period=PERIOD,
                           library=lib, have_abc=True, conflicts=20000)
    if not args.yosys or not args.abc:
        raise RuntimeError("Yosys and yosys-abc are required")
    design = Design(top, "sky130", top, tuple(sources), (clock,) if clock else ())
    lib_link = work.parent / "corner.lib"
    if not lib_link.exists():
        lib_link.symlink_to(LIB)
    if not (work.parent / "latches.v").exists():
        stage_latches(lib, work.parent)
    original, boundary, has_logic, reference = prepare_design(args, design, lib, work)
    if emitted_netlist is not None:
        staged = work / f"{flavor}.v"
        if emitted_netlist.resolve() != staged.resolve():
            shutil.copyfile(emitted_netlist, staged)
    elif mapper and has_logic:
        mapper(work, lib)
        yosys(args, work, f"{flavor}-emit", ["read_liberty -lib -ignore_miss_func ../corner.lib", "read_json wrapper.json",
                                             f"read_verilog {flavor}-cone.v", f"hierarchy -check -top {top}", "flatten",
                                             "clean -purge", "check -assert", f"write_verilog -noattr -noexpr -norename {flavor}.v"])
    else:
        map_and_emit(args, work, top, flavor, has_logic)

    if emitted_netlist is not None or (mapper and has_logic):
        yosys(args, work, f"{flavor}-lint", ["read_liberty -lib -ignore_miss_func ../corner.lib", f"read_verilog {flavor}.v",
                                             f"hierarchy -check -top {top}", "check -assert", f"write_json {flavor}.json"])

    emitted = read_module(work / f"{flavor}.json", top)
    lint(emitted, lib)
    physical = boundaries(emitted, lib, mapped=True)
    cells = [lib.cells[c["type"]] for c in emitted["cells"].values()]
    metrics = {"cells": len(cells), "area_um2": round(sum(cell.area for cell in cells), 6), "lec": "UNKNOWN",
               "liberty_sha256": sha256(LIB)}
    write_json(work / "synthesis.json", metrics)
    metrics.update(prove(args, work, flavor, reference, original, (boundary, physical), emitted))
    write_json(work / "synthesis.json", metrics)
    if shutil.which("sta"):
        try:
            metrics.update(measure(work, flavor, design, PERIOD))
        except RuntimeError as error:
            metrics["sta_error"] = str(error)
        write_json(work / "synthesis.json", metrics)
    return metrics


def check_native_cec(work, top, flavor):
    from dataclasses import asdict
    from evohdl.eda.cec import combinational_equiv
    from verification.blif import read_blif

    lib = load_liberty(LIB)
    original = read_module(work / "reference.json", top)
    original_cells = original["cells"]
    registers = [name for name, cell in sorted(original_cells.items())
                 if cell["type"] in lib.cells and lib.cells[cell["type"]].is_ff]
    for i, name in enumerate(registers):
        original_cells[f"evohdl_state_{i}"] = original_cells.pop(name)
    before = boundaries(original, lib)
    cone, _ = cut_design(original, before)
    reference = read_blif((work / "cone.blif").read_text(encoding="utf-8"))
    reference.inputs.sort(key=lambda pair: int(pair[0][1:]))
    reference = expand_reference(reference, cone, before)
    emitted = read_module(work / f"{flavor}.json", top)
    after = boundaries(emitted, lib, mapped=True)
    if (port_signature(original) != port_signature(emitted) or before.signature != after.signature
            or before.state_init != after.state_init or list(before.sinks) != list(after.sinks)
            or list(before.sources) != list(after.sources)):
        raise ValueError("state and port cut-point signatures differ")
    candidate = proof_aig(emitted, lib, after)
    candidate.inputs = [(f"i{i}", lit) for i, (_, lit) in enumerate(candidate.inputs)]
    proof = asdict(combinational_equiv(reference, candidate, conflict_limit=20000))
    write_json(work / "native-cec.json", proof)
    print(json.dumps(proof))
    return int(proof["status"] != "EQUIVALENT")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--top", default="picorv32")
    parser.add_argument("--clock", default="clk")
    parser.add_argument("--arm", choices=("evohdl", "abc_liberty"), required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--check-netlist", type=Path, help="Prove an existing SKY130 netlist against the RTL")
    parser.add_argument("--check-native-cec", action="store_true")
    parser.add_argument("sources", type=Path, nargs="*", default=[HERE / "rtl/picorv32.v"])
    args = parser.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    if args.check_native_cec:
        return check_native_cec(work, args.top, args.arm)
    mapper = None
    if args.arm == "evohdl" and args.check_netlist is None:
        from benchmarks.competitive_suite.tune import optimize
        mapper = optimize
    metrics = synth(work, args.top, [p.resolve() for p in args.sources], args.clock, args.arm,
                    mapper=mapper, emitted_netlist=args.check_netlist)
    if metrics["lec"] != "EQUIVALENT":
        return 1
    if args.out:
        shutil.copyfile(work / f"{args.arm}.v", args.out)
    print(json.dumps(metrics))
    return 0


if __name__ == "__main__":
    sys.exit(main())
