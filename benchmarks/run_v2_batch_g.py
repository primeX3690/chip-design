"""Run the Batch G PicoRV32 PPA benchmark and available formal IP cut-point checks."""
from __future__ import annotations

import argparse
from itertools import permutations
import json
import re
import shutil
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from benchmarks.industry_ppa_assets import Design, Platform, find_platform, sha256, stage_platform
from benchmarks.industry_ppa_netlist import boundaries, lint, net_name, read_mapped_module
from benchmarks.run_industry_ppa import map_and_emit, prepare, prove, read_module, stage_latches
from evohdl.eda.area_recovery import recover
from evohdl.eda.cec import combinational_equiv, sequential_equiv_matched
from evohdl.eda.elaborate import elaborate
from evohdl.eda.lec import bus_verilog
from evohdl.eda.liberty import LibCell, load_liberty
from evohdl.eda.netlist import NCell, Netlist
from evohdl.eda.netlist_read import read_verilog_netlist
from evohdl.eda.phys_aware import read_timing_netlist
from evohdl.eda.power_opt import PowerOptions, _enable_pin, _names, apply, cycle_view
from evohdl.eda.sta import Constraints, analyze, estimate_power
from evohdl.eda.techmap import techmap
from evohdl.yosys_hier import load_yosys_json

SKY130 = ROOT / "libs/sky130_fd_sc_hd__tt_025C_1v80.lib"
PICO = ROOT / "tapeout_picorv32/rtl/picorv32.v"
PERIODS = {"sky130": 50.0, "nangate45": 20.0, "asap7": 5.0}


def _netlist(path, lib, top="picorv32", clock="clk"):
    return replace(read_timing_netlist(path, top, lib), clock=clock)


def _write_checked_netlist(path, physical, lib):
    net_names = {}
    path.write_text(bus_verilog(physical, lib, net_names=net_names), encoding="utf-8")
    check = read_verilog_netlist(path.read_text(encoding="utf-8"), lib, physical.name)
    if set(check.inputs) != set(physical.inputs) or set(check.outputs) != set(physical.outputs):
        raise ValueError("emitted netlist changed the port bits")
    emitted = {cell.name: cell for cell in check.cells}
    used = {check.resolve(p) for p in check.outputs}
    for cell in check.cells:
        used.update(check.resolve(cell.pins[p]) for p in lib.cells[cell.type].input_pins)
    for original in physical.cells:
        cell = emitted.pop(original.name, None)
        expected = {p: net_names.get(n, n) for p, n in original.pins.items()}
        if cell is None or cell.type != original.type or set(cell.attributes) != set(original.attributes):
            raise ValueError(f"emitted instance changed at {original.name}")
        if any(cell.pins.get(p) != net for p, net in expected.items()):
            raise ValueError(f"emitted pin connection changed at {original.name}")
        # The reader allocates unused names for omitted output pin connections.
        if any(p not in expected and (p not in lib.cells[cell.type].output_pins or net in used)
               for p, net in cell.pins.items()):
            raise ValueError(f"emitted instance gained a connection at {original.name}")
    if emitted or any(check.resolve(p) != net_names.get(physical.resolve(p), physical.resolve(p)) for p in check.outputs):
        raise ValueError("emitted netlist connectivity differs")


def _views(nl, lib):
    domains = {c.pins[r[2]]: c for c in nl.cells if (r := lib.cells[c.type].clock_gate)}
    live = {nl.resolve(port) for port in nl.outputs}
    for inst in nl.cells:
        live.update(nl.resolve(inst.pins[p]) for p in lib.cells[inst.type].input_pins)
    timing_cells, cycle_cells = [], []
    names = _names(nl)
    inverter = None

    def invert(source, output):
        nonlocal inverter
        if inverter is None:
            inverter = min((c for c in lib.combinational_cells()
                            if len(c.input_pins) == 1 and c.truth_table() == 1), key=lambda c: c.area)
        return NCell(next(names), inverter.name, {inverter.input_pins[0]: source, inverter.output_pins[0]: output})

    for inst in nl.cells:
        cell = lib.cells[inst.type]
        if cell.clock_gate:
            continue
        if not cell.is_ff or (cell.ff_clocked_on == "CLK" and cell.output_pins == ["Q"] and
                              (cell.ff_next_state == "D" or _enable_pin(cell))):
            timing_cells.append(inst)
            cycle_cells.append(inst)
            continue
        if len(cell.sequential) != 1:
            raise ValueError(f"{cell.name} has no scalar timing view")
        states, attrs = cell.sequential[0]
        clock, data = attrs.get("clocked_on"), attrs.get("next_state", "").strip()
        inverted_data = data.startswith("!")
        if inverted_data:
            data = data[1:].strip()
        positive = [p for p in cell.output_pins if states and cell.pins[p].function == states[0]]
        negative = [p for p in cell.output_pins if len(states) > 1 and cell.pins[p].function == states[1]]
        if clock not in cell.input_pins or data not in cell.input_pins or len(positive) != 1:
            raise ValueError(f"{cell.name} has no scalar rising-edge timing view")
        output, = positive
        connected = [p for p in cell.output_pins if inst.pins.get(p) in live]
        if set(connected) - set(positive + negative):
            raise ValueError(f"{cell.name} has an unsupported connected output")
        qnet = inst.pins.get(output) or next(names)
        for pos, pin in enumerate([output, *(p for p in connected if p in negative)]):
            kind = f"{cell.name}::scalar::{pin}"
            pins = {"CLK": replace(cell.pins[clock], name="CLK")}
            for source, label in ((data, "D"), (pin, "Q")):
                native_pin = cell.pins[source]
                pins[label] = replace(native_pin, name=label, arcs=[
                    replace(a, related_pin="CLK") for a in native_pin.arcs if a.related_pin == clock])
            if pos:
                pins["D"] = replace(pins["D"], capacitance=0)
            lib.cells.setdefault(kind, LibCell(kind, cell.area, cell.leakage, pins,
                                               is_ff=True, ff_next_state="D", ff_clocked_on="CLK"))
            q = qnet if not pos else inst.pins[pin]
            scalar = NCell(inst.name if not pos else next(names), kind,
                           {"CLK": inst.pins[clock], "D": inst.pins[data], "Q": q}, inst.attributes)
            timing_cells.append(scalar)
            if not pos:
                if inverted_data:
                    inverted = next(names)
                    cycle_cells.append(invert(scalar.pins["D"], inverted))
                    scalar = replace(scalar, pins={**scalar.pins, "D": inverted})
                cycle_cells.append(scalar)
            else:
                cycle_cells.append(invert(qnet, q))
    timing = replace(nl, cells=timing_cells)
    return timing, cycle_view(replace(nl, cells=cycle_cells), lib, domains)


def _measure(physical, lib, timing, functional, cons):
    sta = analyze(timing, lib, cons)
    return {"area": physical.area(lib), "mhz": 1000 / sta.min_period if sta.min_period > 0 else None,
            "cells": len(physical.cells), "setup_wns": sta.wns,
            "power": estimate_power(functional, lib, cons, physical=physical)["total_uW"]}


def _pico_recover(work, original, abc, lib, cons, *, enable_power=False):
    if enable_power:
        initial, initial_lib = original, lib
        original, lib, timing, functional, _ = apply(original, lib, cons, PowerOptions(True, True, True))
        initial_func = _views(initial, initial_lib)[1]
        proof = sequential_equiv_matched(initial_func.to_aig(initial_lib), functional.to_aig(lib), 200_000)
        if proof.status != "EQUIVALENT":
            raise ValueError(f"clock-gating proof returned {proof.status}")
    else:
        timing, functional = _views(original, lib)
    baseline = _measure(original, lib, timing, functional, cons)
    reference = _measure(abc, lib, *_views(abc, lib), cons)
    physical, out_lib, timed, cycle, recovery = recover(
        original, lib, timing, functional, cons, conflict_limit=8_000,
        functional_view=lambda candidate, library: _views(candidate, library)[1],
        target_period=1000 / (1.10 * reference["mhz"]) if "sky130" in lib.name.lower() else 0.0)
    path = work / "batch-g.v"
    _write_checked_netlist(path, physical, out_lib)
    lec = "EQUIVALENT" if physical is original or recovery["lec"] == "EQUIVALENT" else "UNKNOWN"
    method = "RTL cut-point certificate and structural readback"
    if enable_power or physical is not original:
        method += ", matched-state SAT"
    return {"baseline": reference, "before": baseline, "after": _measure(physical, out_lib, timed, cycle, cons),
            "recovery": recovery, "lec": lec, "method": method, "netlist_sha256": sha256(path)}


def _archive_pico(work):
    source = ROOT / "build/v2-batch-a/picorv32"
    candidate, baseline = (source / name / "output.v" for name in ("batch-a", "yosys"))
    lib = load_liberty(SKY130)
    cons = Constraints(period=50, clock_port="clk", default_load=0.01, wire_model="none")
    proof = json.loads((source / "batch-a/metrics.json").read_text())
    if proof["batch_a_lec"] != "EQUIVALENT" or sha256(candidate) != proof["output_sha256"]:
        raise ValueError("cached Batch A netlist failed its provenance check")
    result = _pico_recover(work, _netlist(candidate, lib), _netlist(baseline, lib), lib, cons)
    result["provenance"] = "archived SKY130 Batch A and Yosys+ABC netlists"
    return result


def _recover_mapped_pico(work, pdk, lib=None):
    corner = work / "corner.lib"
    lib = load_liberty(corner) if lib is None else lib
    case = work / "pico"
    references = set()
    for arm in ("abc_liberty", "evohdl"):
        proof = json.loads((case / f"{arm}-proof.json").read_text())
        if proof["lec"] != "EQUIVALENT" or proof["netlist_sha256"] != sha256(case / f"{arm}.v"):
            raise ValueError(f"{arm} mapped netlist did not match its RTL proof")
        references.add(proof["reference_sha256"])
    if len(references) != 1:
        raise ValueError("mapped arms used different RTL cut points")
    mapped, baseline = (read_mapped_module(read_module(case / f"{name}.json", "picorv32"), "picorv32", lib)
                        for name in ("evohdl", "abc_liberty"))
    cons = Constraints(period=PERIODS[pdk], clock_port="clk", default_load=0.01, wire_model="none")
    result = _pico_recover(work, mapped, baseline, lib, cons, enable_power=pdk == "sky130")
    result.update(provenance=f"Yosys RTL synthesis with common {lib.name} Liberty and certified cut points",
                  liberty_sha256=sha256(corner))
    return result


def _fresh_pico(work, pdk, opts):
    yosys, abc = shutil.which(opts.yosys), shutil.which(opts.abc) or shutil.which("abc")
    if not yosys or not abc:
        raise FileNotFoundError("Yosys and yosys-abc are required for fresh synthesis")
    if pdk == "nangate45":
        path = opts.nangate45_lib
        if path is None or not path.is_file():
            raise FileNotFoundError("provide Nangate45 Liberty with --nangate45-lib")
        platform = Platform(pdk, "typical", (path,), ())
    else:
        platform = find_platform(ROOT / "pdk", pdk.upper())
    if not platform.liberty:
        raise FileNotFoundError(f"Liberty unavailable for {pdk}")
    stage_platform(platform, work)
    lib = load_liberty(work / "corner.lib")
    stage_latches(lib, work)
    case = work / "pico"
    case.mkdir(exist_ok=True)
    cons = Constraints(period=PERIODS[pdk], clock_port="clk", default_load=0.01, wire_model="none")
    config = SimpleNamespace(yosys=yosys, abc=abc, timeout=opts.timeout, slang_plugin=None, effort=1,
                             period=cons.period, library=lib, have_abc=True, conflicts=200_000,
                             shared_muxes=pdk in {"nangate45", "asap7"})
    spec, boundary, has_logic, reference = prepare(config, Design("picorv32", "riscv", "picorv32", (PICO,), ("clk",)),
                                                   lib, case)
    for arm in ("abc_liberty", "evohdl"):
        map_and_emit(config, case, "picorv32", arm, has_logic)
        module = read_module(case / f"{arm}.json", "picorv32")
        lint(module, lib)
        evidence = prove(config, case, arm, reference, spec, (boundary, boundaries(module, lib, mapped=True)), module)
        if evidence["lec"] != "EQUIVALENT":
            raise ValueError(f"{arm} RTL-to-mapped proof returned {evidence['lec']}")
    row = _recover_mapped_pico(work, pdk, lib)
    if config.shared_muxes:
        row["provenance"] += ". EvoHDL mapping considered an optimized shared mux decoder candidate"
    if pdk == "asap7":
        row["provenance"] += " with a lower input capacitance cost"
    return row


def _map_state_cut(path, lib, top):
    """Bind archived primitive gates one at a time to the common Liberty."""
    primitives = {"$_NOT_": ("A", 0x1), "$_AND_": ("AB", 0x8), "$_OR_": ("AB", 0xE),
                  "$_XOR_": ("AB", 0x6), "$_MUX_": ("ABS", 0xCA)}
    design = load_yosys_json(path)
    module, = design.modules.values()
    comb = sorted(lib.combinational_cells(), key=lambda cell: (cell.area, cell.name))
    bindings = {}
    for kind in {c["type"] for c in module.cells.values()}:
        inputs, truth = primitives[kind]
        bindings[kind] = next((cell, pins) for cell in comb if len(cell.input_pins) == len(inputs)
                              and len(cell.output_pins) == 1 for pins in permutations(cell.input_pins)
                              if cell.truth_table(list(pins)) == truth)
    named = {bits[0]: name for name, (direction, bits) in module.ports.items() if direction == "input"}

    def wire(bit):
        return named[bit] if bit in named else net_name(bit)

    cells = []
    for inst, raw in module.cells.items():
        kind, connections = raw["type"], raw["connections"]
        lib_cell, input_pins = bindings[kind]
        pins = {pin: wire(connections[p][0]) for pin, p in zip(input_pins, primitives[kind][0])}
        pins[lib_cell.output_pins[0]] = wire(connections["Y"][0])
        cells.append(NCell(inst, lib_cell.name, pins))
    aliases = {name: wire(bits[0]) for name, (direction, bits) in module.ports.items() if direction == "output"}
    return Netlist(top, list(named.values()), list(aliases), cells, aliases)


def _ip_proof(work, ip, lib, catalog=None):
    if ip == "i2c":
        rtl = ROOT / "benchmarks/external/benchmarks/random_control/i2c.v"
        if not rtl.is_file():
            raise FileNotFoundError("EPFL I2C RTL unavailable")
        text = rtl.read_text(encoding="utf-8")
        top = re.search(r"\bmodule\s+(\\?[^\s(]+)", text)[1].strip("\\")
        spec = elaborate(text, top)
        mapped = techmap(spec, lib, "area", name=ip)
        scope = "EPFL I2C benchmark RTL"
    else:
        core = "aes256_sha3_engine" if ip == "aes" else "spi_uart_can_peripherals"
        source = catalog / core if catalog is not None else ROOT / "build/v2-batch-e" / f"{core}-final"
        origin = "catalog" if catalog is not None else "archived Batch E"
        certificate = json.loads((source / "lec_certificate.json").read_text())
        hashes = {"gate_sha256": "gate.v", "rtl_sha256": f"{core}.sv",
                  "lec_log_sha256": "lec.log", "script_sha256": "cut.abc"}
        if certificate["lec"] != "PASS" or any(certificate[key] != sha256(source / name) for key, name in hashes.items()):
            raise ValueError("catalog artifact did not match its RTL proof")
        from evohdl.ip_catalog import _cutpoints
        cuts = work / f"{core}-state-cuts"
        cuts.mkdir(exist_ok=True)
        for name in ("gold.json", "gate.json"):
            shutil.copyfile(source / name, cuts / name)
        state_bits = _cutpoints(cuts, core)
        for name in ("gold-cut.json", "gate-cut.json"):
            if sha256(cuts / name) != sha256(source / name):
                raise ValueError(f"regenerated state cut differs from archived {name}")
        mapped = _map_state_cut(cuts / "gate-cut.json", lib, ip)
        scope = f"{core} public outputs and {state_bits} next-state cuts, chained to the {origin} RTL proof"
    cons = Constraints(period=50, wire_model="none")
    physical, result_lib, _, functional, stats = recover(mapped, lib, mapped, mapped, cons, conflict_limit=8_000)
    path = work / f"{ip}-batch-g.v"
    _write_checked_netlist(path, physical, result_lib)
    if ip == "i2c":
        gate = functional.to_aig(result_lib)
        result = (sequential_equiv_matched if spec.latches else combinational_equiv)(spec, gate, 8_000)
        lec, method = result.status, result.method
    else:
        # Each bound Liberty truth table was exhaustively checked in its wired
        # pin order. Induction over the combinational cut certifies the binding.
        # Chain that proof with the native SAT certificate for any recovery edits
        # and a structural readback check on the serialized cut.
        lec = "EQUIVALENT" if physical is mapped or stats["lec"] == "EQUIVALENT" else "UNKNOWN"
        method = "ABC certificate, exhaustive Liberty bindings, structural readback"
        if physical is not mapped:
            method += ", Batch G SAT"
    return {"lec": lec, "method": method, "scope": scope, "recovery": stats}


def _markdown(report):
    ppa = ["# Batch G Closure Patch PicoRV32 PPA", "",
           "| PDK | Area Δ | Frequency Δ | Power Δ | Area recovered | Cell count Δ from pass input | Post-map LEC | Targets met |",
           "|---|---:|---:|---:|---:|---:|---|---|"]
    details = []
    for pdk, row in report["ppa"].items():
        if "after" not in row:
            ppa.append(f"| {pdk} | — | — | — | — | — | Blocked | Unmeasured |")
            details.append(f"- {pdk} · {row['error']}")
            continue
        values = [100 * (row["after"][key] / row["baseline"][key] - 1) for key in ("area", "mhz", "power")]
        win = "Yes" if _wins(pdk, row) else "No"
        saved = row["before"]["area"] - row["after"]["area"]
        cells = 100 * (row["after"]["cells"] / row["before"]["cells"] - 1)
        ppa.append(f"| {pdk} | {values[0]:+.2f}% | {values[1]:+.2f}% | {values[2]:+.2f}% | {saved:.4f} | {cells:+.2f}% | {row['lec']} | {win} |")
        before, after, recovery = row["baseline"], row["after"], row["recovery"]
        details.append(f"- {pdk} used {row['provenance']}. Yosys+ABC measured {before['area']:.2f} library area units, "
                       f"{before['mhz']:.3f} MHz, and {before['power']:.3f} µW. The resulting EvoHDL netlist measured "
                       f"{after['area']:.2f}, {after['mhz']:.3f} MHz, and {after['power']:.3f} µW.")
        hold = recovery.get("hold_wns_ns")
        if hold is not None:
            initial_violations = recovery.get("electrical_violations_before", recovery["electrical_violations"])
            hold_before = recovery["hold_wns_before_ns"]
            details.append(f"- {pdk} recovery reported setup WNS {recovery['setup_wns_ns']:+.4f} ns, "
                           f"hold WNS {hold_before:+.4f} ns before and {hold:+.4f} ns after, "
                           f"and {initial_violations} electrical violations before "
                           f"recovery and {recovery['electrical_violations']} after. Recovery status was {recovery['status']}.")
        details.append(f"- {pdk} inserted {recovery['hold_buffers']} hold buffers, accepted {recovery['downsized']} "
                       f"strict-area downsizes, {recovery.get('power_swaps', 0)} same-area power swaps, "
                       f"{recovery['critical_upsizes']} critical upsizes, "
                       f"{recovery['critical_splits']} critical fanout splits, {recovery['buffer_collapses']} buffer or "
                       f"inverter collapses, and {recovery['odc_rewrites']} logic rewrites.")
    ppa.extend(["", *details, "", "Each comparison uses the same Liberty and ideal-clock constraints on both arms. "
                "The power estimate covers switching and leakage. Deltas are measured against Yosys+ABC, "
                "and area recovered is the change from the EvoHDL pass input in Liberty area units. "
                "A passing row requires lower area and power, nonnegative setup and hold WNS, no new electrical violations, "
                "equivalence, and higher frequency. SKY130 must exceed the reference frequency by more than 10%.", ""])
    lec = ["# Batch G formal LEC", "", "| Design | Result | Proof scope | Method |", "|---|---|---|---|"]
    for name, row in report["lec"].items():
        scope = row.get("scope", row.get("error", "")).replace("|", "\\|")
        lec.append(f"| {name} | {row.get('lec', 'BLOCKED')} | {scope} | {row.get('method', '')} |")
    lec.extend(["", "CAN, UART, and SPI are ports of the same catalog peripheral and share its proof. "
                "The AES result covers the combined catalog AES-256/SHA-3 core."])
    return "\n".join(ppa), "\n".join([*lec, ""])


def _wins(pdk, row):
    if "after" not in row:
        return False
    recovery = row["recovery"]
    hold = recovery.get("hold_wns_ns")
    return (row["after"]["area"] < row["baseline"]["area"] and
            row["after"]["mhz"] > (1.10 if pdk == "sky130" else 1.0) * row["baseline"]["mhz"] and
            row["after"]["power"] < row["baseline"]["power"] and row["lec"] == "EQUIVALENT" and
            recovery.get("setup_wns_ns", -1) >= 0 and hold is not None and hold >= 0 and
            recovery["electrical_violations"] <= recovery["electrical_violations_before"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, default=ROOT / "build/v2-batch-g/benchmark")
    parser.add_argument("--ppa-report", type=Path, default=ROOT / "benchmarks/TRIPLE_WIN_PPA_REPORT.md")
    parser.add_argument("--lec-report", type=Path, default=ROOT / "LEC_REPORT.md")
    parser.add_argument("--nangate45-lib", type=Path)
    parser.add_argument("--ip-catalog-dir", type=Path, help="directory with verified IP catalog generation outputs")
    parser.add_argument("--yosys", default="yosys")
    parser.add_argument("--abc", default="yosys-abc")
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--archived-sky130", action="store_true", help="reuse the certified SKY130 Batch A comparison inputs")
    parser.add_argument("--reuse-mapped", action="store_true", help="rerun recovery on the certified mapped arms in --work")
    opts = parser.parse_args(argv)
    opts.work = opts.work.resolve()
    opts.work.mkdir(parents=True, exist_ok=True)
    report = {"ppa": {}, "lec": {}}
    for pdk in PERIODS:
        work = opts.work / pdk
        work.mkdir(exist_ok=True)
        try:
            if pdk == "sky130" and opts.archived_sky130:
                row = _archive_pico(work)
            elif opts.reuse_mapped:
                row = _recover_mapped_pico(work, pdk)
            else:
                row = _fresh_pico(work, pdk, opts)
        except Exception as exc:
            row = {"error": f"{type(exc).__name__}: {exc}"}
        report["ppa"][pdk] = row
        report["lec"][f"PicoRV32 ({pdk})"] = {"lec": row.get("lec", "BLOCKED"),
                                             "scope": row.get("provenance", row.get("error", "")),
                                             "method": row.get("method", "")}
        print(pdk, row, flush=True)
    lib = load_liberty(SKY130)
    for ip in ("can", "i2c", "aes"):
        try:
            row = _ip_proof(opts.work, ip, lib, opts.ip_catalog_dir)
        except Exception as exc:
            row = {"error": f"{type(exc).__name__}: {exc}"}
        report["lec"][ip.upper()] = row
        print(ip, row, flush=True)
    for ip in ("UART", "SPI"):
        report["lec"][ip] = report["lec"]["CAN"].copy()
    (opts.work / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    ppa, lec = _markdown(report)
    opts.ppa_report.write_text(ppa, encoding="utf-8")
    opts.lec_report.write_text(lec, encoding="utf-8")
    complete = all(row.get("lec") == "EQUIVALENT" for row in report["lec"].values())
    wins = all(_wins(pdk, row) for pdk, row in report["ppa"].items())
    return 0 if wins and complete else 1


if __name__ == "__main__":
    sys.exit(main())
