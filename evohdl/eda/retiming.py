"""Realize a Leiserson-Saxe plan with reset-preserving scalar register moves."""
from __future__ import annotations

import ctypes as C
from collections import deque
from dataclasses import replace

import numpy as np

from evohdl.eda import native
from evohdl.eda.cec import bmc_equiv
from evohdl.eda.netlist import CONST0, CONST1, NCell
from evohdl.eda.native_sta import _p
from evohdl.eda.power_opt import _names, _plain_ff
from evohdl.eda.sta import analyze
from evohdl.eda.techmap import nominal_delay


def retime(nl, lib, cons):
    cells = lib.cells
    if any(c.type not in cells for c in nl.cells):
        return nl, {"moves": 0, "status": "contains a black-box boundary"}
    has_boundaries = any(c.attributes or cells[c.type].clock_gate or cells[c.type].scan_clock_gate or
                         cells[c.type].ff_bank or len(cells[c.type].sequential) > 1 for c in nl.cells)
    if len(nl.cells) <= 126 and not has_boundaries:
        return _retime_small(nl, lib, cons)
    summary = {"moves": 0, "status": "no eligible improvement within verified retiming windows"}
    if len(nl.cells) > 20_000 or not nl.clock:
        return nl, {**summary, "status": "outside bounded flat retiming flow"}

    eligible = {}
    for c in nl.cells:
        cell = cells[c.type]
        if c.attributes or cell.ff_bank or cell.clock_gate or cell.scan_clock_gate or len(cell.sequential) > 1:
            continue
        if cell.is_ff:
            if not _plain_ff(cell) or nl.resolve(c.pins["CLK"]) != nl.clock:
                continue
        elif len(cell.output_pins) != 1 or cell.pins[cell.output_pins[0]].expr is None:
            continue
        eligible[c.name] = c
    try:
        drivers, fanouts = nl.drivers(lib), nl.fanouts(lib)
        sta = analyze(nl, lib, cons)
    except (ValueError, KeyError, IndexError):
        return nl, {**summary, "status": "unsupported full-netlist timing view"}
    top_outputs = {nl.resolve(p) for p in nl.outputs}
    names = _names(nl)
    priority = [step.inst for step in sta.critical_path if step.inst in eligible]
    priority += [c.name for c in eligible.values() if cells[c.type].is_ff]
    tried = set()
    attempts = 0
    for name in priority:
        if name in tried:
            continue
        if attempts >= 3:
            break
        todo, members = deque((name,)), {name}
        while todo and len(members) < 96:
            c = eligible[todo.popleft()]
            model = cells[c.type]
            neighbors = [drivers[nl.resolve(c.pins[p])][0].name for p in model.input_pins if p != "CLK"
                         and nl.resolve(c.pins[p]) in drivers]
            for p in model.output_pins:
                neighbors.extend(sink.name for sink, _ in fanouts.get(c.pins[p], []))
            for node in sorted(neighbors):
                if node in eligible and node not in members and len(members) < 96:
                    members.add(node)
                    todo.append(node)
        tried.update(members)
        part = [c for c in nl.cells if c.name in members]
        if not any(cells[c.type].is_ff for c in part):
            continue
        attempts += 1
        ins, outs = set(), set()
        for c in part:
            for p in cells[c.type].input_pins:
                net = nl.resolve(c.pins[p])
                if net not in (CONST0, CONST1) and (net not in drivers or drivers[net][0].name not in members):
                    ins.add(net)
            for p in cells[c.type].output_pins:
                net = c.pins[p]
                if net in top_outputs or any(sink.name not in members for sink, _ in fanouts.get(net, [])):
                    outs.add(net)
        if not outs or nl.clock not in ins:
            continue
        window = replace(nl, cells=[replace(c, pins={p: nl.resolve(net) if p in cells[c.type].input_pins else net
                                                    for p, net in c.pins.items()}) for c in part],
                         inputs=sorted(ins), outputs=sorted(outs), aliases={})
        window, report = _retime_small(window, lib, cons, names=names)
        if not report["moves"] or any(window.resolve(p) != p for p in outs):
            continue
        merged = replace(nl, cells=[c for c in nl.cells if c.name not in members] + window.cells)
        try:
            end = analyze(merged, lib, cons).min_period
        except ValueError:
            continue
        if end < sta.min_period - 1e-6:
            return merged, {**report, "window_cells": len(part), "period_before_ns": sta.min_period, "period_after_ns": end}
    return nl, {**summary, "windows_examined": attempts}


def _retime_small(nl, lib, cons, *, names=None):
    summary = {"moves": 0, "status": "no eligible improvement"}
    kernel = native.load()
    solve = getattr(kernel, "evo_retime_plan", None) if kernel else None
    if solve is None:
        return nl, {**summary, "status": "native retiming unavailable"}
    if len(nl.cells) > 126:
        return nl, {**summary, "status": "outside bounded flat retiming region"}
    cells = lib.cells
    if any(c.type not in cells for c in nl.cells):
        return nl, {**summary, "status": "contains a black-box boundary"}

    def can_move_ff(c):
        return not c.attributes and _plain_ff(cells[c.type]) and nl.resolve(c.pins["CLK"]) == nl.clock

    flops = [c for c in nl.cells if can_move_ff(c)]
    if not flops or len({c.type for c in flops}) != 1:
        return nl, summary
    flop_kind = flops[0].type
    if any(cells[c.type].clock_gate or cells[c.type].scan_clock_gate or cells[c.type].ff_bank or
           len(cells[c.type].sequential) > 1 for c in nl.cells):
        return nl, {**summary, "status": "contains protected clocks or register banks"}
    movable = {}
    for c in nl.cells:
        cell = cells[c.type]
        if c.attributes or cell.is_ff or len(cell.output_pins) != 1 or not cell.input_pins or len(cell.input_pins) > 6:
            continue
        try:
            if cell.truth_table() & 1 == 0:
                movable[c.name] = len(movable)+1
        except (TypeError, KeyError):
            continue
    n = len(movable)+2
    source, sink = 0, n-1
    drivers = nl.drivers(lib)
    protected = {c.name for c in nl.cells if c.name not in movable and not can_move_ff(c)}

    def trace(net):
        visited = set()
        while (entry := drivers.get(nl.resolve(net))) and can_move_ff(entry[0]):
            f = entry[0]
            if f.name in visited:
                return source, 0, True
            visited.add(f.name)
            net = f.pins["D"]
        return movable.get(entry[0].name, source) if entry else source, len(visited), bool(entry and entry[0].name in protected)

    weights, d, fixed = [], np.zeros(n), np.zeros(n, dtype=np.uint8)
    fixed[source] = fixed[sink] = 1
    for c in nl.cells:
        v = movable.get(c.name)
        if v is None and can_move_ff(c):
            continue
        if v is not None:
            d[v] = nominal_delay(cells[c.type])
        for p in cells[c.type].input_pins:
            u, w, boundary = trace(c.pins[p])
            if v is not None:
                weights.append((u,v,w))
                if boundary:
                    fixed[v] = 1
            else:
                weights.append((u,sink,w))
                fixed[u] = 1
    for port in nl.outputs:
        u, w, _ = trace(port)
        weights.append((u,sink,w))
    array = np.asarray(weights, dtype=np.int32)
    labels = np.zeros(n, dtype=np.int32)
    target = C.c_double()
    solve.argtypes, solve.restype = [C.c_int, C.c_int, *([C.c_void_p]*5)], C.c_int
    if solve(n, len(weights), _p(array), _p(d), _p(fixed), _p(labels), C.byref(target)) or not labels.any():
        return nl, summary

    trial = replace(nl, cells=[replace(c, pins=c.pins.copy()) for c in nl.cells], aliases=nl.aliases.copy())
    initial_period = analyze(nl, lib, cons).min_period
    if names is None:
        names = _names(trial)

    def move(gate, forward):
        cell = cells[gate.type]
        out_pin, = cell.output_pins
        out = gate.pins[out_pin]
        if forward:
            dr = trial.drivers(lib)
            inputs = {p: dr.get(trial.resolve(gate.pins[p])) for p in cell.input_pins}
            if not all(item and can_move_ff(item[0]) for item in inputs.values()):
                return False
            old = {item[0].name: item[0].pins["Q"] for item in inputs.values()}
            for pin, item in inputs.items():
                gate.pins[pin] = item[0].pins["D"]
            internal = next(names)
            gate.pins[out_pin] = internal
            trial.cells.append(NCell(next(names), flop_kind, {"D": internal, "Q": out, "CLK": nl.clock}))
            live = set(trial.fanouts(lib)) | {trial.resolve(p) for p in trial.outputs}
            trial.cells = [c for c in trial.cells if c.name not in old or old[c.name] in live]
            return True
        fanouts = trial.fanouts(lib)
        users = fanouts.get(out, [])
        if not users or out in {trial.resolve(p) for p in trial.outputs} or not all(
                p == "D" and can_move_ff(c) for c, p in users):
            return False
        remove = {c.name for c, _ in users}
        old_outputs = {c.pins["Q"] for c, _ in users}
        replacement = min(old_outputs)
        if any(trial.resolve(p) in old_outputs and p in old_outputs and p != replacement for p in trial.outputs):
            return False
        trial.cells = [c for c in trial.cells if c.name not in remove]
        for c in trial.cells:
            for p in cells[c.type].input_pins:
                if trial.resolve(c.pins[p]) in old_outputs:
                    c.pins[p] = replacement
        for p in trial.outputs:
            if trial.resolve(p) in old_outputs:
                trial.aliases[p] = replacement
        for p in cell.input_pins:
            q = next(names)
            trial.cells.append(NCell(next(names), flop_kind, {"D": gate.pins[p], "Q": q, "CLK": nl.clock}))
            gate.pins[p] = q
        gate.pins[out_pin] = replacement
        return True

    total = int(np.abs(labels).sum())
    if total > 126:
        return nl, {**summary, "status": "register move limit reached"}
    by_name = {c.name: c for c in trial.cells}
    pending = {name: int(labels[i]) for name, i in movable.items() if labels[i]}
    while pending:
        changed = False
        for name in list(pending):
            forward = pending[name] < 0
            if move(by_name[name], forward):
                changed = True
                pending[name] += 1 if forward else -1
                if not pending[name]:
                    del pending[name]
        if not changed:
            return nl, {**summary, "status": "plan cannot preserve reset and protected boundaries"}
    final = analyze(trial, lib, cons).min_period
    if final >= initial_period - 1e-6:
        return nl, {**summary, "status": "measured timing did not improve"}
    proof = bmc_equiv(nl.to_aig(lib), trial.to_aig(lib), k=8)
    if proof.status != "EQUIVALENT":
        return nl, {**summary, "status": f"retiming verification returned {proof.status}"}
    return trial, {"moves": total, "status": "equivalent by reset-preserving register moves",
                   "period_before_ns": initial_period, "period_after_ns": final, "model_target_ns": target.value}
