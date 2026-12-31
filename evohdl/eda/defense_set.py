"""Build an SET guard from characterized delay and Muller C-element cells."""
from __future__ import annotations

import ctypes as C
import itertools
import math
import re
from dataclasses import replace

from evohdl.eda.liberty import LibertyError, _FuncParser, eval_function
from evohdl.eda.netlist import NCell
from evohdl.eda.power_opt import PROTECT_CLOCK


def settled_library(lib, name):
    """Validate the state table and project the C-element after both paths settle."""
    guard = lib.cells.get(name)
    if guard is None or guard.latch is None or len(guard.input_pins) != 2 or len(guard.output_pins) != 1:
        raise ValueError("SET guard must be a two-input characterized C-element with a Liberty latch group")
    state, spec = guard.latch
    a, b = guard.input_pins
    q = guard.output_pins[0]
    try:
        if not state or guard.pins[q].function != state[0] or "clear" in spec or "preset" in spec:
            raise ValueError("SET guard must expose its non-inverting latch output without async controls")
        enable = _FuncParser(spec["enable"]).parse()
        data = _FuncParser(spec["data_in"]).parse()
        for av, bv, old in itertools.product((0, 1), repeat=3):
            pins = {a: av, b: bv, state[0]: old}
            next_q = eval_function(data, pins) if eval_function(enable, pins) else old
            if next_q != (av if av == bv else old):
                raise ValueError("SET guard latch does not implement Muller C-element behavior")
    except (KeyError, LibertyError):
        raise ValueError("SET guard has an unsupported Liberty state expression") from None
    for p in (a, b):
        _arcs(guard, p, q)
    projection = replace(guard, pins={**guard.pins, q: replace(guard.pins[q], expr=_FuncParser(f"{a}&{b}").parse())})
    return replace(lib, cells={**lib.cells, name: projection})


def _arcs(cell, pin, output):
    arc = next((a for a in cell.pins[output].arcs if a.related_pin == pin and a.timing_type == "combinational"), None)
    keys = ("cell_rise", "cell_fall")
    if arc is None or not all(k in arc.tables for k in keys):
        raise ValueError(f"SET cell {cell.name} needs rise and fall timing arcs from {pin} to {output}")
    return [arc.tables[k] for k in keys]


def insert(edit, options, outputs):
    from evohdl.eda.defense import _kernel

    nl, lib = edit.nl, edit.lib
    delay = lib.cells.get(options.set_delay_cell)
    guard = lib.cells[options.set_guard_cell]
    if (delay is None or delay.is_ff or len(delay.input_pins) != 1 or len(delay.output_pins) != 1 or
            delay.pins[delay.output_pins[0]].expr is None or delay.truth_table() != 0x2):
        raise ValueError("SET delay cell must be a characterized non-inverting buffer")
    delay_in, delay_out = delay.input_pins[0], delay.output_pins[0]
    in_a, in_b = guard.input_pins
    out_q = guard.output_pins[0]
    tables = _arcs(delay, delay_in, delay_out)
    samples = [v for t in tables for row in t.values for v in row]
    samples = (C.c_double * len(samples))(*samples)
    bound = _kernel("evo_set_min_delay", C.c_double, C.c_int, C.POINTER(C.c_double))(len(samples), samples)
    if (not math.isfinite(options.set_raw_delay_ps) or options.set_raw_delay_ps < 0 or
            bound * 1000 - options.set_raw_delay_ps < 100):
        raise ValueError("SET delay lower bound minus raw path allowance must be at least 100 ps")
    ports = tuple(options.set_ports) or tuple(dict.fromkeys([
        *outputs, *(n for n in nl.inputs if re.search(r"(?:rst|reset|irq|interrupt)", n, re.I))]))
    available = set(outputs) | {n for n in nl.inputs if n not in (nl.clock, "scan_enable", "sca_eval") and
                                not n.startswith(("key_in[", "scan_in["))}
    if not ports or len(set(ports)) != len(ports) or not set(ports) <= available:
        raise ValueError("SET ports must be distinct input or output bits and exclude clock and mode controls")
    drivers = nl.drivers(lib)
    paths = []
    for name in ports:
        if name in nl.inputs:
            raw, filtered = name, next(edit.names)
            for cell in nl.cells:
                for p in lib.cells[cell.type].input_pins:
                    if nl.resolve(cell.pins[p]) == raw:
                        cell.pins[p] = filtered
            for alias, src in list(nl.aliases.items()):
                if src == raw:
                    nl.aliases[alias] = filtered
        else:
            raw, filtered = nl.resolve(name), next(edit.names)
            if raw == name and (driver := drivers.get(name)):
                cell, out = driver
                wire = next(edit.names)
                cell.pins[out] = wire
                # LEC does not use this as a state cut if it's a comb output.
                # A flop driving an output directly must keep its cut name.
                if lib.cells[cell.type].is_ff:
                    edit.equal[wire] = edit.equal.get(name, name)
                raw = wire
            # Preserve internal fanout and aliases when a port gets its own guard.
            for sink in nl.cells:
                for p in lib.cells[sink.type].input_pins:
                    if sink.pins[p] == name:
                        sink.pins[p] = raw
            for alias, src in list(nl.aliases.items()):
                if src == name:
                    nl.aliases[alias] = raw
            nl.aliases[name] = filtered
        delayed = next(edit.names)
        paths.append((raw, delayed))
        nl.cells.append(NCell(next(edit.names), delay.name, {delay_in: raw, delay_out: delayed}, PROTECT_CLOCK))
        nl.cells.append(NCell(next(edit.names), guard.name, {in_a: raw, in_b: delayed, out_q: filtered}, PROTECT_CLOCK))
    return {"ports": list(ports), "delay_cell": delay.name, "guard_cell": guard.name, "paths": paths,
            "liberty_grid_min_delay_ps": bound * 1000, "raw_path_allowance_ps": options.set_raw_delay_ps,
            "minimum_grid_aperture_ps": bound * 1000 - options.set_raw_delay_ps}


def verify_aperture(report, lib, observations, parasitics):
    cell = lib.cells[report["delay_cell"]]
    tables = _arcs(cell, cell.input_pins[0], cell.output_pins[0])
    for port, (raw, delayed) in zip(report["ports"], report["paths"]):
        rise, fall, _ = observations[raw]
        load = observations[delayed][2]
        if not all(rise is not None and fall is not None and
                   table.idx1[0] <= min(rise, fall) <= max(rise, fall) <= table.idx1[-1] and
                   table.idx2[0] <= load <= table.idx2[-1] for table in tables):
            raise ValueError(f"SET guard on {port} is outside the delay cell's characterized slew or load grid")
        if parasitics and raw in parasitics and parasitics[raw][1] * 1000 > report["raw_path_allowance_ps"]:
            raise ValueError(f"SET guard on {port} exceeds its raw path wire delay allowance")
    report["nominal_slew_and_load"] = "IN_GRID"
