"""Opt-in post-mapping power passes for flat netlists."""
from __future__ import annotations

import ctypes as C
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from itertools import permutations

import numpy as np

from evohdl.eda import native
from evohdl.eda.liberty import LibCell, LibertyError, Pin, _FuncParser, eval_function
from evohdl.eda.netlist import CONST0, CONST1, NCell


@dataclass(frozen=True)
class PowerOptions:
    clock_gating: bool = False
    mbff: bool = False
    multi_vt: bool = False
    benchmark_macros: bool = False
    cryo_icg: bool = False


PROTECT_CLOCK = ("keep", "DONT_TOUCH", "NO_RETIME")


def _function(name, args):
    kernel = native.load()
    fn = getattr(kernel, name, None) if kernel else None
    if fn is not None:
        fn.argtypes, fn.restype = args, C.c_int if name in ("evo_leakage_recover", "evo_batch_hold") else None
    return fn


def _banks(rows, clock=False, widths=0, *, area_recovery=False):
    n = len(rows)
    if not n:
        return ()
    from evohdl.eda.native_sta import _p
    vp = C.c_void_p
    if clock:
        fn = _function("evo_clock_banks", [C.c_int, vp, vp])
    else:
        name = "evo_area_mbff_banks" if area_recovery else "evo_mbff_banks"
        fn = _function(name, [C.c_int, vp, C.c_int, vp])
    result = defaultdict(list)
    if fn is not None:
        data = np.asarray(rows, dtype=np.int32)
        ids = np.empty(n, dtype=np.int32)
        if clock:
            fn(n, _p(data), _p(ids))
        else:
            fn(n, _p(data), widths, _p(ids))
        for i, first in enumerate(ids):
            if first >= 0:
                result[int(first)].append(i)
        return result.values()
    # Same order and grouping when the user explicitly disables the native kernel.
    grouped = defaultdict(list)
    for i, row in enumerate(rows):
        grouped[row].append(i)
    for key in sorted(grouped):
        group = grouped[key]
        if clock and len(group) >= 4:
            result[group[0]] = group
        if not clock:
            start = 0
            for width in (8, 4, 2):
                if widths & width:
                    while start + width <= len(group):
                        result[group[start]] = group[start:start + width]
                        start += width
    return tuple(result[k] for k in sorted(result))


def _plain_ff(cell):
    return (cell.is_ff and set(cell.pins) == {"CLK", "D", "Q"} and cell.ff_clocked_on == "CLK"
            and cell.ff_next_state == "D" and len(cell.sequential) == 1
            and bool(cell.sequential[0][0]) and cell.pins["Q"].function == cell.sequential[0][0][0]
            and not {"clear", "preset"}.intersection(cell.sequential[0][1]))


def _async_controls(attrs):
    signals = {}
    for role in ("clear", "preset"):
        if role not in attrs:
            continue
        pin = re.fullmatch(r"\s*(!)?\s*([A-Za-z_]\w*)\s*(')?\s*", attrs[role])
        if pin is None:
            return None
        signals[role] = (pin[2], bool(pin[1]) == bool(pin[3]))
    # Simultaneous set/reset may override the stored complement in Liberty.
    return signals if len(signals) <= 1 else None


def _mergeable_ff(cell):
    if len(cell.sequential) != 1 or not cell.is_ff or cell.ff_next_state != "D" or cell.ff_clocked_on != "CLK":
        return None
    args, attrs = cell.sequential[0]
    controls = _async_controls(attrs)
    if controls is None or not args or cell.output_pins != ["Q"] or cell.pins["Q"].function != args[0]:
        return None
    if set(cell.input_pins) != {"CLK", "D", *(pin for pin, _ in controls.values())}:
        return None
    return controls


def _mux_pins(cell):
    pins = cell.input_pins
    if len(pins) != 3 or len(cell.output_pins) != 1 or cell.is_ff or cell.clock_gate or cell.ff_bank:
        return None
    for order in permutations(pins):
        try:
            if cell.truth_table(list(order)) == 0xE4:  # order: select, data-0, data-1
                return order
        except (KeyError, TypeError):
            return None
    return None


def _enable_pin(cell):
    if not cell.is_ff or len(cell.sequential) != 1 or cell.ff_clocked_on != "CLK" or not cell.ff_next_state:
        return None
    args, controls = cell.sequential[0]
    if not args or {"clear", "preset"} & controls.keys() or cell.output_pins != ["Q"]:
        return None
    extra = set(cell.input_pins) - {"D", "CLK"}
    if len(extra) != 1 or len(cell.input_pins) != 3 or cell.pins["Q"].function != args[0]:
        return None
    enable, = extra
    try:
        expr = _FuncParser(cell.ff_next_state).parse()
        truth = eval_function(expr, {enable: 0xAA, args[0]: 0xCC, "D": 0xF0}, 0xFF)
    except (KeyError, LibertyError):
        return None
    return (enable, truth == 0xE4) if truth in (0xE4, 0xD8) else None


@dataclass(frozen=True)
class Feedback:
    ff: NCell
    mux: tuple[NCell, ...] | None
    enable: str
    active: bool
    data: str
    removable: bool


def _mux_cone(root, q, drivers, fanout, visible, nl, models):
    """Match a mux split across a small number of mapped gates."""
    queue = [(frozenset((root,)), ())]
    visited = {queue[0][0]}
    for leaves, expanded in queue:
        if len(leaves) == 3 and q in leaves:
            other = sorted(leaves - {q})
            for enable, data in (other, other[::-1]):
                if enable in (CONST0, CONST1):
                    continue
                values = {q: 0xCC, enable: 0xAA, data: 0xF0}
                for out, cell in reversed(expanded):
                    pins, tt = models[cell.type]
                    if any(nl.resolve(cell.pins[p]) not in values for p in pins):
                        break
                    args = [values[nl.resolve(cell.pins[p])] for p in pins]
                    values[out] = sum(((tt >> sum(((a >> i) & 1) << p for p, a in enumerate(args))) & 1) << i
                                      for i in range(8))
                if values.get(root) in (0xE4, 0xD8):
                    # Delete a source only if every consumer is deleted as well.
                    dead = set()
                    removable = []
                    for out, cell in expanded:
                        if out not in visible and (out == root or all(c.name in dead for c, _ in fanout[out])):
                            dead.add(cell.name)
                            removable.append(cell)
                    return enable, values[root] == 0xE4, data, tuple(removable)
        if len(expanded) == 4 or len(queue) >= 32:
            continue
        for leaf in sorted(leaves - {q}):
            src = drivers.get(leaf)
            if src is None or src[0].attributes or src[0].type not in models:
                continue
            cell = src[0]
            inputs = {nl.resolve(cell.pins[p]) for p in models[cell.type][0]}
            next_leaves = (leaves - {leaf}) | inputs
            if len(next_leaves) <= 4 and next_leaves not in visited:
                visited.add(next_leaves)
                queue.append((next_leaves, (*expanded, (leaf, cell))))
    return None


def _feedback(nl, lib):
    drivers = nl.drivers(lib)
    fanout = nl.fanouts(lib)
    visible = {nl.resolve(n) for n in nl.outputs}
    muxes = {t: roles for t, cell in lib.cells.items() if (roles := _mux_pins(cell))}
    enabled = {t: role for t, cell in lib.cells.items() if (role := _enable_pin(cell))}
    models = {c.name: (c.input_pins, c.truth_table()) for c in lib.combinational_cells()
              if 1 <= len(c.input_pins) <= 3 and len(c.output_pins) == 1}
    rows = []
    for ff in nl.cells:
        if ff.attributes:
            continue
        if ff.type in enabled:
            p, active = enabled[ff.type]
            en = nl.resolve(ff.pins[p])
            if en not in (CONST0, CONST1):
                rows.append(Feedback(ff, None, en, active, nl.resolve(ff.pins["D"]), True))
            continue
        if _mergeable_ff(lib.cells[ff.type]) is None:
            continue
        d = nl.resolve(ff.pins["D"])
        source = drivers.get(d)
        if source is None or source[0].attributes:
            continue
        mux = source[0]
        q = ff.pins["Q"]
        exclusive = d not in visible and len(fanout[d]) == 1
        if mux.type in muxes:
            s, a, b = (nl.resolve(mux.pins[p]) for p in muxes[mux.type])
            if (a == q) != (b == q) and s not in (CONST0, CONST1):
                rows.append(Feedback(ff, (mux,), s, a == q, b if a == q else a, exclusive))
                continue
        if exclusive and (match := _mux_cone(d, q, drivers, fanout, visible, nl, models)):
            enable, active, data, removed = match
            rows.append(Feedback(ff, removed, enable, active, data, True))
    return rows


def _names(nl):
    used = set(nl.inputs) | set(nl.outputs) | set(nl.aliases.values())
    for cell in nl.cells:
        used.update(cell.pins.values())
        used.add(cell.name)
    i = 0
    while True:
        name = f"__evo_pwr_{i}"
        i += 1
        if name not in used:
            used.add(name)
            yield name


def _clock_gate(nl, lib, rows, names, *, cryo=False):
    plain = min((c for c in lib.cells.values() if _plain_ff(c)), key=lambda c: (c.area, c.name), default=None)
    rows = [row for row in rows if row.removable and
            (plain is not None if row.mux is None else _plain_ff(lib.cells[row.ff.type]))
            and nl.clock in nl.inputs and nl.resolve(row.ff.pins["CLK"]) == nl.clock]
    if not rows:
        return {}, 0
    if cryo:
        by_enable = defaultdict(list)
        for i, row in enumerate(rows):
            by_enable[row.enable, row.active].append(i)
        groups = by_enable.values()
    else:
        ids = {}
        groups = _banks([(0, ids.setdefault(r.enable, len(ids)), int(r.active)) for r in rows], clock=True)
    candidates = sorted((c for c in lib.cells.values() if c.clock_gate), key=lambda c: (c.area, c.name))
    candidates = [c for c in candidates if set(c.clock_gate) == set(c.input_pins + c.output_pins)]
    if cryo:
        candidates = [c for c in candidates if c.latch and any(
            {"cell_rise", "cell_fall"} <= a.tables.keys()
            for a in c.pins[c.clock_gate[2]].arcs if a.related_pin == c.clock_gate[0])]
        if not candidates:
            return {}, 0
    fns = lib.combinational_cells()
    inverter = next((c for c in sorted(fns, key=lambda c: (c.area, c.name))
                     if len(c.input_pins) == len(c.output_pins) == 1 and c.truth_table() == 1), None)
    removed, domains, added = set(), {}, []
    gated_bits = 0
    pending = list(reversed(list(groups)))
    while pending:
        group = pending.pop()
        enable, active = rows[group[0]].enable, rows[group[0]].active
        if candidates:
            # Do not drive a bank above the characterization range. The flat
            # wire term gives a capacitance allowance before clock-tree synthesis.
            cap = sum((lib.cells[rows[i].ff.type] if rows[i].mux is not None else plain).pins["CLK"].capacitance
                      + 0.0015 for i in group)
            fitting = []
            for cell in candidates:
                clk_pin, _, out_pin = cell.clock_gate
                limits = [max(t.idx2) for arc in cell.pins[out_pin].arcs if arc.related_pin == clk_pin
                          for key, t in arc.tables.items() if key in ("cell_rise", "cell_fall")]
                if not limits or cap <= min(limits):
                    fitting.append(cell)
            if not fitting:
                if len(group) >= (2 if cryo else 8):
                    split = len(group)//2
                    pending.extend((group[split:], group[:split]))
                continue
        if not active:
            if inverter is None:
                continue
            inverted = next(names)
            added.append(NCell(next(names), inverter.name, {inverter.input_pins[0]: enable, inverter.output_pins[0]: inverted}))
            enable = inverted
        if candidates:
            icg = fitting[0]
        else:
            macro = "EVOHDL_ICG"
            if macro in lib.cells and not lib.cells[macro].clock_gate:
                continue
            if macro not in lib.cells:
                lib.cells[macro] = LibCell(macro, 0, pins={p: Pin(p, direction) for p, direction in
                                          (("CLK", "input"), ("GATE", "input"), ("GCLK", "output"))},
                                          clock_gate=("CLK", "GATE", "GCLK"))
                nl.macro_verilog[macro] = f"""module {macro}(input CLK, GATE, output GCLK);
  (* keep = 1, DONT_TOUCH = 1, NO_RETIME = 1 *) reg gate_latched;
  always @* if (!CLK) gate_latched = GATE;
  assign GCLK = CLK & gate_latched;
endmodule"""
            icg = lib.cells[macro]
        clk, en, out = icg.clock_gate
        gated = next(names)
        instance = NCell(next(names), icg.name, {clk: nl.clock, en: enable, out: gated}, PROTECT_CLOCK)
        added.append(instance)
        domains[gated] = instance
        for i in group:
            row = rows[i]
            if row.mux is None:
                row.ff.type = plain.name
                row.ff.pins = {"Q": row.ff.pins["Q"], "D": row.data, "CLK": gated}
            else:
                row.ff.pins.update(D=row.data, CLK=gated)
                removed.update(c.name for c in row.mux)
            gated_bits += 1
    nl.cells = [c for c in nl.cells if c.name not in removed] + added
    return domains, gated_bits


def _vt(cell):
    tag = re.sub(r"\W+", "_", cell.vt_group.upper())
    aliases = {"LOW_VT": "LVT", "STANDARD_VT": "RVT", "REGULAR_VT": "RVT", "HIGH_VT": "HVT"}
    if tag in aliases:
        return aliases[tag]
    match = re.search(r"(?:^|[_\W])([LRS]VT|HVT)(?:[_\W]|\d|$)", (tag or cell.name.upper()))
    return "RVT" if match and match[1] == "SVT" else match[1] if match else ""


def _multi_vt(nl, lib, cons, margin=0.05):
    from evohdl.eda.native_sta import FlatSta, _p
    vp = C.c_void_p
    fn = _function("evo_leakage_recover", [vp, vp, vp, vp] + [C.c_double]*5)
    if fn is None:
        return 0, "native STA unavailable"
    targets = {}
    signature = lambda c: (tuple(c.input_pins), tuple(c.output_pins), c.truth_table())
    candidates = [c for c in lib.combinational_cells() if len(c.input_pins) <= 6 and len(c.output_pins) == 1]
    for cell in sorted(candidates, key=lambda c: (c.leakage, c.area, c.name)):
        if _vt(cell) == "HVT" and all(any(a.related_pin == p and {"cell_rise", "cell_fall"} <= a.tables.keys()
                                         for a in cell.pins[cell.output_pins[0]].arcs) for p in cell.input_pins):
            targets.setdefault(signature(cell), cell)
    if not targets:
        return 0, "no characterized HVT variants"
    matches = {}
    for c in candidates:
        if _vt(c) in ("LVT", "RVT"):
            target = targets.get(signature(c))
            if target and 0 <= target.leakage < c.leakage:
                matches[c.name] = target.name
    if not matches:
        return 0, "no lower-leakage pin-compatible HVT variants"
    try:
        flat = FlatSta(nl, lib, cons, batch_wire=True)
    except native.Unsupported as exc:
        return 0, str(exc)
    replacements = np.asarray([flat.tl.cidx[matches[c.type]] if not c.attributes and c.type in matches else -1
                               for c in flat.comb], dtype=np.int32)
    count = fn(flat.tl.h, flat.h, _p(flat.type), _p(replacements), cons.period, cons.uncertainty,
               cons.input_transition, flat.wire_cap, margin)
    if count < 0:
        raise ValueError("combinational loop during leakage recovery")
    for cell, kind in zip(flat.comb, flat.type):
        cell.type = flat.tl.cell_names[kind]
    return count, "completed"


def _bank_layout(cell):
    if cell.ff_bank:
        args, controls = cell.ff_bank
        if len(args) != 3 or args[2] not in ("2", "4", "8") or not controls.get("next_state"):
            return None
        width = int(args[2])
        clock = controls.get("clocked_on")
        data = [(f"{controls['next_state']}[{i}]") for i in range(width)]
        outputs = []
        for i in range(width):
            q = [p for p in cell.output_pins if p.endswith(f"[{i}]") and
                 cell.pins[p].function in (args[0], f"{args[0]}[{i}]")]
            if len(q) != 1:
                return None
            outputs.append(q[0])
        bits = list(zip(data, outputs))
        shared = _async_controls(controls)
    else:
        if len(cell.sequential) not in (2, 4, 8):
            return None
        bits = []
        clock = cell.sequential[0][1].get("clocked_on")
        shared = _async_controls(cell.sequential[0][1])
        for args, state in cell.sequential:
            if not args or state.get("clocked_on") != clock or _async_controls(state) != shared:
                return None
            q = [p for p in cell.output_pins if cell.pins[p].function == args[0]]
            if len(q) != 1:
                return None
            bits.append((state.get("next_state"), q[0]))
    if not clock or shared is None or clock not in cell.input_pins:
        return None
    expected = {p for p, _ in bits} | {clock} | {pin for pin, _ in shared.values()}
    if expected != set(cell.input_pins) or {q for _, q in bits} != set(cell.output_pins):
        return None
    return clock, bits


def _hold(cell):
    arc = next((a for a in cell.pins["D"].arcs if a.timing_type == "hold_rising" and a.related_pin == "CLK"), None)
    if arc is None or not {"rise_constraint", "fall_constraint"} <= arc.tables.keys():
        return np.inf
    return max(v for t in arc.tables.values() for row in t.values for v in row)


def _same_async_timing(source, bank, width, clock, bits, old_pin, new_pin):
    """Require an unchanged characterized reset path when collapsing shared pins."""
    old, new = source.pins[old_pin], bank.pins[new_pin]
    if not np.isclose(width * old.capacitance, new.capacitance, rtol=1e-9, atol=0.0):
        return False
    old_checks = [a for a in old.arcs if a.related_pin == "CLK"]
    new_checks = [replace(a, related_pin="CLK") for a in new.arcs if a.related_pin == clock]
    if not {"recovery_rising", "removal_rising"} <= {a.timing_type for a in old_checks if a.tables} or old_checks != new_checks:
        return False
    old_paths = [a for a in source.pins["Q"].arcs if a.related_pin == old_pin and a.tables]
    return bool(old_paths) and all(old_paths == [replace(a, related_pin=old_pin) for a in bank.pins[q].arcs
                                                if a.related_pin == new_pin and a.tables] for _, q in bits)


def _timing_ok(nl, lib, cons, changed):
    from evohdl.eda.native_sta import FlatSta, _p
    # A bank must have characterized clock-to-Q, setup and hold on every lane.
    holds = np.asarray([_hold(lib.cells[c.type]) for c in nl.cells if lib.cells[c.type].is_ff])
    vp = C.c_void_p
    hold = _function("evo_batch_hold", [vp, vp, vp, vp] + [C.c_double]*4 + [vp])
    if hold is None or not np.isfinite(holds[changed]).all():
        return False
    try:
        flat = FlatSta(nl, lib, cons, batch_wire=True)
    except native.Unsupported:
        return False
    slacks = np.empty(len(holds))
    rc = hold(flat.tl.h, flat.h, _p(flat.type), _p(holds), cons.period, cons.uncertainty,
              cons.input_transition, flat.wire_cap, _p(slacks))
    if rc or not (slacks[changed] >= 0.05).all():
        return False
    setup = np.zeros(5)
    rc = native.load().evo_sta(flat.tl.h, flat.h, _p(flat.type), cons.period, cons.uncertainty,
                               cons.input_transition, flat.wire_cap, _p(setup), None)
    return rc == 0 and setup[0] >= 0.05


def _mbff(nl, lib, cons, enable_by_ff, names, benchmark_macros, *, widths=(2, 4), validate=None, base_timing=None):
    def tiers():
        banks = defaultdict(list)
        for cell in lib.cells.values():
            layout = _bank_layout(cell)
            if layout and len(layout[1]) in widths:
                banks[len(layout[1])].append((cell, layout))
        for group in banks.values():
            group.sort(key=lambda c: (c[0].area, c[0].name))
        return banks

    def benchmark_cells(source):
        banks = {}
        for width in (2, 4):
            name = f"EVOHDL_MBFF{width}_{source.name}"
            if name in lib.cells:
                continue
            body, states = [], []
            controls = _mergeable_ff(source)
            shared = {pin: source.pins[pin] for pin, _ in controls.values()}
            pins = {"CLK": source.pins["CLK"], **shared}
            for bit in range(width):
                d, q, iq = f"D{bit}", f"Q{bit}", f"IQ{bit}"
                pins[d] = replace(source.pins["D"], name=d)
                pins[q] = replace(source.pins["Q"], name=q, function=iq)
                ctrl_attrs = {role: source.sequential[0][1][role] for role in controls}
                states.append(((iq,), {"next_state": d, "clocked_on": "CLK", **ctrl_attrs}))
                ctl = "".join(f", .{pin}({pin})" for pin in shared)
                body.append(f"  {source.name} bit{bit} (.CLK(CLK), .D({d}), .Q({q}){ctl});")
            cell = LibCell(name, source.area*width, source.leakage*width, pins, sequential=tuple(states))
            for pin in ("CLK", *shared):
                pins[pin] = replace(pins[pin], capacitance=pins[pin].capacitance*width)
            ports = ", ".join(f"input {p}" if v.direction == "input" else f"output {p}" for p, v in pins.items())
            banks[width] = [(cell, _bank_layout(cell))]
            yield width, banks[width][0], "\n".join([f"module {name}({ports});", *body, "endmodule"])

    banks = tiers()
    groups = defaultdict(list)
    for cell in nl.cells:
        if not cell.attributes and cell.type not in nl.macro_verilog and _mergeable_ff(lib.cells[cell.type]) is not None:
            groups[cell.type].append(cell)
    merged, expansions, removed = [], {}, set()
    timing_cells = (base_timing or nl).cells
    for kind, ffs in groups.items():
        source = lib.cells[kind]
        source_controls = _mergeable_ff(source)
        choices = dict(banks)
        macro_defs = {}
        if benchmark_macros:
            for width, candidate, body in benchmark_cells(lib.cells[kind]):
                if width not in choices:
                    choices[width] = [candidate]
                    macro_defs[candidate[0].name] = body
        if not choices:
            continue
        classes = {}
        controls = [tuple(nl.resolve(c.pins[pin]) for pin, _ in source_controls.values()) +
                    (nl.resolve(c.pins["CLK"]), enable_by_ff.get(c.name)) for c in ffs]
        rows = [classes.setdefault(key, len(classes)) for key in controls]
        for group in _banks(rows, widths=sum(choices), area_recovery=validate is not None):
            for bank, (clock, bits) in choices[len(group)]:
                attrs = bank.ff_bank[1] if bank.ff_bank else bank.sequential[0][1]
                target_controls = _async_controls(attrs)
                if ({role: active for role, (_, active) in target_controls.items()} !=
                        {role: active for role, (_, active) in source_controls.items()}):
                    continue
                if any(not _same_async_timing(source, bank, len(group), clock, bits, source_controls[role][0], pin)
                       for role, (pin, _) in target_controls.items()):
                    continue
                if bank.area > source.area * len(group) or (
                    validate is not None and (bank.area >= source.area * len(group) or bank.leakage > source.leakage * len(group))
                ):
                    continue
                inst = NCell(next(names), bank.name, {clock: ffs[group[0]].pins["CLK"]})
                for role, (pin, _) in target_controls.items():
                    inst.pins[pin] = ffs[group[0]].pins[source_controls[role][0]]
                lanes = []
                for idx, (d, q) in zip(group, bits):
                    original = ffs[idx]
                    inst.pins.update({d: original.pins["D"], q: original.pins["Q"]})
                    lane_type = f"{bank.name}::lane{len(lanes)}"
                    dp, qp = bank.pins[d], bank.pins[q]
                    # Normalize the shared clock's pin name for the existing scalar STA API.
                    ld = replace(dp, name="D", arcs=[replace(a, related_pin="CLK") for a in dp.arcs if a.related_pin == clock])
                    lq = replace(qp, name="Q", arcs=[replace(a, related_pin="CLK") for a in qp.arcs if a.related_pin == clock])
                    if not any(a.timing_type == "setup_rising" for a in ld.arcs) or not any(
                            a.timing_type == "rising_edge" and {"cell_rise", "cell_fall"} <= a.tables.keys() for a in lq.arcs):
                        break
                    lib.cells[lane_type] = LibCell(lane_type, 0, pins={"D": ld, "Q": lq, "CLK": bank.pins[clock]}, is_ff=True)
                    lanes.append(NCell(original.name, lane_type, original.pins.copy()))
                if len(lanes) != len(group):
                    continue
                trial = dict(expansions)
                trial.update((lane.name, lane) for lane in lanes)
                timing = replace(nl, cells=[trial.get(c.name, c) for c in timing_cells])
                selected = {lane.name for lane in lanes}
                if validate is None:
                    indices = [i for i, c in enumerate(c for c in timing.cells if lib.cells[c.type].is_ff) if c.name in selected]
                    if not _timing_ok(timing, lib, cons, indices):
                        continue
                else:
                    all_removed = removed | selected
                    physical = replace(nl, cells=[c for c in nl.cells if c.name not in all_removed] + merged + [inst])
                    if not validate(physical, timing):
                        continue
                expansions = trial
                lib.cells[bank.name] = bank
                if bank.name in macro_defs:
                    nl.macro_verilog[bank.name] = macro_defs[bank.name]
                merged.append(inst)
                removed.update(selected)
                break
    timing = replace(nl, cells=[expansions.get(c.name, c) for c in timing_cells])
    nl.cells = [c for c in nl.cells if c.name not in removed] + merged
    return timing, len(merged), len(removed)


def apply(nl, lib, cons, options):
    """Return physical netlist/library and cycle-level and data-timing views."""
    lib = replace(lib, cells=lib.cells.copy())
    nl = replace(nl, cells=[replace(c, pins=c.pins.copy()) for c in nl.cells], macro_verilog={})
    names = _names(nl)
    stats = {"clock_gates": 0, "gated_bits": 0, "mbff_cells": 0, "merged_bits": 0, "vt_swaps": 0}
    # A library with no declared wire model has the same loads as the no-wire model.
    if cons.wire_model == "liberty" and not lib.wire_loads.get(cons.wire_load_name or lib.default_wire_load or ""):
        cons = replace(cons, wire_model="none")
    if options.multi_vt:
        stats["vt_swaps"], stats["multi_vt_status"] = _multi_vt(nl, lib, cons)
    domains = {}
    if options.clock_gating or options.mbff:
        rows = _feedback(nl, lib)
    if options.clock_gating:
        domains, stats["gated_bits"] = _clock_gate(nl, lib, rows, names, cryo=options.cryo_icg)
        stats["clock_gates"] = len(domains)
        stats["uncharacterized_clock_gates"] = sum(c.type in nl.macro_verilog for c in domains.values())
    timing = nl
    if options.mbff:
        controls = {row.ff.name: (row.enable, row.active) for row in rows}
        timing, stats["mbff_cells"], stats["merged_bits"] = _mbff(nl, lib, cons, controls, names, options.benchmark_macros)
    domain_names = {c.name for c in domains.values()}
    timing = replace(timing, cells=[c for c in timing.cells if c.name not in domain_names])
    functional = cycle_view(timing, lib, domains)
    return nl, lib, timing, functional, stats


def cycle_view(nl, lib, domains=None):
    """Reduce Liberty enable flip-flops and generated clocks to synchronous hold/update logic."""
    if domains is None:
        domains = {}
    enabled = {t: spec for t, cell in lib.cells.items() if (spec := _enable_pin(cell))}
    if domains or any(c.type in enabled for c in nl.cells):
        # A low-transparent ICG samples its enable at the rising edge. Reduce its
        # clock semantics to the exact hold/update transition for latch-matched SAT.
        mux = next((c for c in lib.cells.values() if _mux_pins(c)), None)
        if mux is None:
            kind = "__evo_cycle_mux"
            while kind in lib.cells:
                kind += "_"
            mux = LibCell(kind, 0, pins={p: Pin(p, "input") for p in ("S", "A", "B")})
            mux.pins["Y"] = Pin("Y", "output", expr=_FuncParser("(!S&A)|(S&B)").parse())
            lib.cells[kind] = mux
        plain = min((c for c in lib.cells.values() if _plain_ff(c)), key=lambda c: (c.area, c.name), default=None)
        sel, a, b = _mux_pins(mux)
        functional = replace(nl, cells=[])
        names = _names(nl)
        for c in nl.cells:
            gate = domains.get(c.pins.get("CLK")) if lib.cells[c.type].is_ff else None
            if gate is None and c.type not in enabled:
                functional.cells.append(c)
                continue
            if gate is None:
                p, active = enabled[c.type]
                enable, clock = c.pins[p], c.pins["CLK"]
                if plain is None:
                    raise ValueError("no scalar DFF model for the enabled register")
                kind = plain.name
            else:
                clk, en, _ = lib.cells[gate.type].clock_gate
                enable, clock, active = gate.pins[en], gate.pins[clk], True
                kind = c.type
            d = next(names)
            low, high = (c.pins["Q"], c.pins["D"]) if active else (c.pins["D"], c.pins["Q"])
            functional.cells.append(NCell(next(names), mux.name, {sel: enable, a: low, b: high, mux.output_pins[0]: d}))
            functional.cells.append(replace(c, type=kind, pins={"Q": c.pins["Q"], "D": d, "CLK": clock}))
        return functional
    return nl
