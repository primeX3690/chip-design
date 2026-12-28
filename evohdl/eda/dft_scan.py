"""Recognize Liberty scan transitions, stitch chains, and check functional mode."""
from __future__ import annotations

import ctypes as C
import itertools
import json
from dataclasses import replace

import numpy as np

from evohdl.eda import native
from evohdl.eda.liberty import LibCell, LibertyError, Pin, _FuncParser, eval_function
from evohdl.eda.netlist import NCell
from evohdl.eda.native_sta import _p
from evohdl.eda.power_opt import _async_controls, _bank_layout, _enable_pin, _mergeable_ff, _mux_pins, _names


def _ranges(bits, chains):
    offsets = np.empty(chains+1, dtype=np.int32)
    lib = native.load()
    fn = getattr(lib, "evo_scan_ranges", None) if lib else None
    if fn is None:
        base, extra = divmod(bits, chains)
        return [i*base+min(i, extra) for i in range(chains+1)]
    fn.argtypes = [C.c_int, C.c_int, C.c_void_p]
    fn.restype = C.c_int
    if fn(bits, chains, _p(offsets)):
        raise ValueError("invalid scan-chain count")
    return offsets.tolist()


def _source(cell):
    asyncs = _mergeable_ff(cell)
    if asyncs is not None:
        return asyncs, None
    if (en := _enable_pin(cell)) is not None:
        return {}, en
    return None


def _scan_match(cell, source):
    if not cell.is_ff or len(cell.sequential) != 1 or cell.ff_clocked_on != "CLK" or cell.output_pins != ["Q"]:
        return None
    state, attrs = cell.sequential[0]
    if not state or cell.pins["Q"].function != state[0] or not cell.ff_next_state:
        return None
    controls = _async_controls(attrs)
    expected, en = source
    if controls is None or {k: active for k, (_, active) in controls.items()} != {k: active for k, (_, active) in expected.items()}:
        return None
    names = set(cell.input_pins) - {"CLK", "D", *(p for p, _ in controls.values())}
    if "D" not in cell.input_pins or len(names) != (3 if en else 2):
        return None
    try:
        expr = _FuncParser(cell.ff_next_state).parse()
    except LibertyError:
        return None
    for order in itertools.permutations(sorted(names)):
        se, si = order[:2]
        data, shift, select, q, enable = 0xAAAAAAAA, 0xCCCCCCCC, 0xF0F0F0F0, 0xFF00FF00, 0xFFFF0000
        use = data
        env = {"D": data, se: select, si: shift, state[0]: q}
        if en:
            env[order[2]] = enable
            if not en[1]:
                enable ^= 0xFFFFFFFF
            use = (enable & data) | (~enable & q)
        try:
            actual = eval_function(expr, env, 0xFFFFFFFF)
        except KeyError:
            return None
        if actual == ((select & shift) | (~select & use)):
            pinmap = {dst: expected[role][0] for role, (dst, _) in controls.items()}
            if en:
                pinmap[order[2]] = en[0]
            return se, si, pinmap
    return None


def insert(nl, lib, count):
    """Return the physical scan netlist, its library, and SE=0 proof metadata."""
    if count < 1:
        raise ValueError("scan-chain count must be positive")
    lib = replace(lib, cells=lib.cells.copy())
    candidates = sorted((c for c in lib.cells.values() if c.is_ff), key=lambda c: (c.area, c.name))
    scan_gates = sorted((c for c in lib.cells.values() if c.scan_clock_gate), key=lambda c: (c.area, c.name))
    nl = replace(nl, cells=[replace(c, pins=c.pins.copy()) for c in nl.cells], aliases=nl.aliases.copy(),
                 macro_verilog=getattr(nl, "macro_verilog", {}).copy())
    names = _names(nl)
    connected = set(nl.inputs + nl.outputs)
    for c in nl.cells:
        connected.update(c.pins.values())
    if "scan_enable" in connected or any(f"{prefix}[{i}]" in connected for i in range(count) for prefix in ("scan_in", "scan_out")):
        raise ValueError("existing design uses reserved scan signal names")
    gates = {c.pins[roles[2]]: c for c in nl.cells if (roles := lib.cells[c.type].clock_gate)}
    compatible = {}
    units = []
    unsupported = []
    macros = {}

    def match(cell):
        if cell.name not in compatible:
            desc = _source(cell)
            compatible[cell.name] = None
            if desc is not None:
                compatible[cell.name] = next(((s, match) for s in candidates if (match := _scan_match(s, desc))), None)
                if compatible[cell.name] is None and not desc[0] and not desc[1]:
                    mux = next((c for c in lib.cells.values() if _mux_pins(c)), None)
                    if mux is not None:
                        sel, d0, d1 = _mux_pins(mux)
                        kind = f"EVOHDL_SCAN_{cell.name}"
                        pins = {**cell.pins, "SE": Pin("SE", "input"), "SI": Pin("SI", "input")}
                        macro = LibCell(kind, cell.area + mux.area, cell.leakage + mux.leakage, pins, is_ff=True)
                        macros[kind] = (f"module {kind}(input CLK, D, SE, SI, output Q);\n"
                                        f"  wire selected;\n  {mux.name} sm (.{sel}(SE), .{d0}(D), .{d1}(SI), .{mux.output_pins[0]}(selected));\n"
                                        f"  {cell.name} ff (.CLK(CLK), .D(selected), .Q(Q));\nendmodule")
                        compatible[cell.name] = (macro, ("SE", "SI", {}))
        return compatible[cell.name]

    for c in nl.cells:
        cell = lib.cells[c.type]
        if cell.ff_bank or len(cell.sequential) > 1:
            bank = _bank_layout(cell)
            if bank is None or c.attributes:
                unsupported.append(c.name)
                continue
            cp, lane_pins = bank
            attrs = cell.ff_bank[1] if cell.ff_bank else cell.sequential[0][1]
            controls = _async_controls(attrs)
            scalar = next((s for s in candidates if (desc := _mergeable_ff(s)) is not None and
                           {r: pol for r, (_, pol) in desc.items()} == {r: pol for r, (_, pol) in controls.items()}), None)
            selected = match(scalar) if scalar else None
            if selected is None:
                unsupported.append(c.name)
                continue
            shared = {pin: c.pins[controls[r][0]] for r, (pin, _) in _mergeable_ff(scalar).items()}
            lanes = [NCell(next(names), scalar.name, {"CLK": c.pins[cp], "D": c.pins[d], "Q": c.pins[q], **shared})
                     for d, q in lane_pins]
        elif cell.is_ff and not c.attributes and (selected := match(cell)) is not None:
            lanes = [c]
        else:
            if cell.is_ff:
                unsupported.append(c.name)
            continue
        clock = nl.resolve(lanes[0].pins["CLK"])
        gate = gates.get(clock)
        master = nl.resolve(gate.pins[lib.cells[gate.type].clock_gate[0]]) if gate else clock
        if master != nl.clock or (gate and not scan_gates and gate.type not in nl.macro_verilog):
            unsupported.append(c.name)
            continue
        units.extend((c.name, lane, selected, gate) for lane in lanes)
    if not units:
        raise ValueError("no compatible scan flip-flops on the primary clock")
    offsets = _ranges(len(units), count)
    added, changed_gates, chains = [], {}, []
    probe = {}
    for i in range(count):
        start, finish = f"scan_in[{i}]", f"scan_out[{i}]"
        current = start
        steps = []
        for parent, original, (scan, (se, si, pinmap)), gate in units[offsets[i]:offsets[i+1]]:
            if gate and gate.name not in changed_gates:
                cp, en, op = lib.cells[gate.type].clock_gate
                if scan_gates:
                    test_gate = next((g for g in scan_gates if g.area >= lib.cells[gate.type].area), scan_gates[-1])
                    sc, ge, go, te = test_gate.scan_clock_gate
                    pins = {sc: gate.pins[cp], ge: gate.pins[en], go: gate.pins[op], te: "scan_enable"}
                    changed_gates[gate.name] = replace(gate, type=test_gate.name, pins=pins)
                else:
                    or_gate = next((c for c in lib.combinational_cells() if len(c.input_pins) == 2 and c.truth_table() == 0xE), None)
                    if or_gate is None:
                        raise ValueError("scan capture requires an ICG test-enable input")
                    a, b = or_gate.input_pins
                    en_net = next(names)
                    added.append(NCell(next(names), or_gate.name, {a: gate.pins[en], b: "scan_enable", or_gate.output_pins[0]: en_net}))
                    changed_gates[gate.name] = replace(gate, pins={**gate.pins, en: en_net})
            pins = {p: original.pins[p] for p in ("CLK", "D", "Q")}
            pins.update({scan_pin: original.pins[orig_pin] for scan_pin, orig_pin in pinmap.items()})
            pins[se], pins[si] = "scan_enable", current
            added.append(replace(original, type=scan.name, pins=pins))
            probe[original.name] = (parent, original, scan.name, se, si)
            lib.cells[scan.name] = scan
            if scan.name in macros:
                nl.macro_verilog[scan.name] = macros[scan.name]
            steps.append({"instance": original.name, "si": si, "so": "Q", "clock": original.pins["CLK"]})
            current = original.pins["Q"]
        chains.append({"name": f"chain_{i}", "scan_in": start, "scan_out": finish, "cells": steps})
        nl.aliases[finish] = current
    removed = {parent for parent, *_ in units}
    cells = [changed_gates.get(c.name, c) for c in nl.cells if c.name not in removed] + added
    used_types = {c.type for c in cells}
    macros = {name: model for name, model in nl.macro_verilog.items()
              if name in used_types or not name.startswith("EVOHDL_MBFF")}
    out = replace(nl, cells=cells, inputs=[*nl.inputs, "scan_enable", *(c["scan_in"] for c in chains)],
                  outputs=[*nl.outputs, *(c["scan_out"] for c in chains)], macro_verilog=macros)
    # Validate the actual stitched connectivity and projection, including bank lanes.
    generated = {c.name: c for c in out.cells}
    for chain in chains:
        scan = chain["scan_in"]
        for step in chain["cells"]:
            cell = generated[step["instance"]]
            _, original, kind, se, si = probe[cell.name]
            if cell.type != kind or cell.pins[se] != "scan_enable" or cell.pins[si] != scan:
                raise ValueError("scan-chain stitching verification failed")
            if any(cell.pins[p] != original.pins[p] for p in ("CLK", "D", "Q")):
                raise ValueError("scan changed a functional connection")
            scan = cell.pins["Q"]
        if out.aliases[chain["scan_out"]] != scan:
            raise ValueError("scan-out does not connect to the last register")
    return out, lib, {"scan_enable": "scan_enable", "chains": chains, "scan_bits": len(units),
                      "unscanned": unsupported, "functional_mode": "SE=0 structural transition verified"}


def write_scan_metadata(directory, metadata):
    (directory / "scan_chains.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    chains = metadata["chains"]
    lines = [f"SCANCHAINS {len(chains)} ;"]
    for chain in chains:
        lines.extend([f"- {chain['name']}", f"  + START PIN {chain['scan_in']}", f"  + STOP PIN {chain['scan_out']}", "  + ORDERED"])
        lines.extend(f"    {c['instance']} ( IN {c['si']} ) ( OUT {c['so']} )" for c in chain["cells"])
        lines.append("  ;")
    lines.append("END SCANCHAINS")
    (directory / "scan_chains.def").write_text("\n".join(lines) + "\n", encoding="utf-8")
