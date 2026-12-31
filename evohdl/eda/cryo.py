"""Opt-in flat Cryo-CMOS synthesis, timing and pulse constraints."""
from __future__ import annotations

import ctypes as C
import math
import random
import re
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from evohdl.eda import native
from evohdl.eda.liberty import Table, _unit_scale
from evohdl.eda.native_sta import FlatSta, _p, analyze_native
from evohdl.eda.netlist import CONST0, CONST1, NCell
from evohdl.eda.power_opt import PROTECT_CLOCK, _names
from evohdl.eda.sta import WIRE_CAP_PER_FANOUT, _arcs_for, _glob
from evohdl.eda.techmap import TechMapper


@dataclass(frozen=True)
class CryoOptions:
    temperature: str = "4K"
    power_first: bool = False
    jitter_ps: float = 25.0
    ports: tuple[str, ...] = ()
    voltage: float | None = None

    def __post_init__(self):
        if self.temperature not in ("4K", "77K"):
            raise ValueError("Cryo-CMOS temperature must be 4K or 77K")
        if not math.isfinite(self.jitter_ps) or self.jitter_ps <= 0:
            raise ValueError("pulse jitter limit must be finite and positive")
        if self.voltage is not None and not 0.15 <= self.voltage <= 0.60:
            raise ValueError("Cryo-CMOS voltage must lie in 0.15–0.60 V")


def _kernel(symbol, args, result=C.c_int):
    lib = native.load()
    fn = getattr(lib, symbol, None) if lib else None
    if fn is None:
        raise ValueError("build the C++17 native kernel to use Cryo-CMOS")
    fn.argtypes, fn.restype = args, result
    return fn


def _kelvin(temp, voltage):
    if temp is not None and temp < 0:
        return temp + 273.15
    if temp is not None and voltage <= 0.60 and (abs(temp - 4.2) < 0.2 or abs(temp - 77.0) < 1):
        return temp
    return 300.0 if temp is None else temp + 273.15


def _stack(cell):
    if cell.cryo_stack is not None:
        if cell.cryo_stack < 1:
            raise ValueError(f"nonpositive cryo_stack_depth on {cell.name}")
        return cell.cryo_stack
    n = len(cell.input_pins)
    if 2 <= n <= 6 and not (cell.is_ff or cell.latch or cell.ff_bank or cell.clock_gate or cell.scan_clock_gate) and len(cell.output_pins) == 1:
        pin = cell.pins[cell.output_pins[0]]
        if pin.expr is not None:
            try:
                truth = cell.truth_table()
            except KeyError:
                return 1
            full = (1 << (1 << n)) - 1
            last = 1 << ((1 << n) - 1)
            if truth in (last, full ^ last, 1, full ^ 1):
                return n
    return 1


def prepare_library(lib, options):
    target = 4.2 if options.temperature == "4K" else 77.0
    corner = lib.operating_corner
    if corner is None and lib.temperature is None and len(lib.operating_conditions) == 1:
        corner = next(iter(lib.operating_conditions))
    temp, voltage = lib.operating_conditions.get(corner, (None, None))
    source_v = lib.voltage if voltage is None else voltage
    source = _kelvin(lib.temperature if temp is None else temp, source_v)
    if not (math.isfinite(source) and source > 0 and math.isfinite(source_v) and source_v > 0):
        raise ValueError("invalid source Liberty operating corner")
    measured = abs(source - target) < (0.2 if target < 5 else 1) and 0.15 <= source_v <= 0.60
    if not measured and not 250 <= source <= 350:
        raise ValueError(f"Liberty tables describe {source:g} K, requested {target:g} K. Load the matching corner or a room-temperature library.")
    if measured and options.voltage is not None and not math.isclose(options.voltage, source_v):
        raise ValueError("requested voltage differs from the characterized Liberty corner")
    vdd = source_v if measured else options.voltage or (0.50 if target < 5 else 0.55)
    model = _kernel("evo_cryo_model", [C.c_double] * 4 + [C.c_int, C.c_void_p])
    default = np.empty(6)
    if model(target, source_v, vdd, 0.30, 1, _p(default)):
        raise ValueError("invalid Cryo-CMOS PVT inputs")
    wire = lib.cryo_wire_scale or (tuple(map(float, default[4:])) if not measured else (1.0, 1.0))
    if any(not math.isfinite(v) or v <= 0 for v in wire):
        raise ValueError("cryogenic interconnect scales must be finite and positive")

    cells, excluded = {}, []
    leak_unit = _unit_scale(lib.leakage_unit, {"mw": 1e6, "uw": 1e3, "nw": 1.0, "pw": 1e-3, "fw": 1e-6,
                                               "w": 1e9}, 1.0)
    factors = {}
    for name, cell in lib.cells.items():
        stack = _stack(cell)
        min_v = cell.cryo_min_voltage
        if min_v is not None and not (math.isfinite(min_v) and min_v > 0):
            raise ValueError(f"invalid cryo_min_voltage on {name}")
        if (min_v is not None and vdd < min_v) or (vdd <= 0.50 and stack >= 4):
            excluded.append(name)
            continue
        if measured:
            cells[name] = cell if leak_unit == 1 else replace(cell, leakage=cell.leakage * leak_unit)
            continue
        group = cell.vt_group.lower()
        vt = 0.255 if any(mark in group for mark in ("lvt", "low")) else 0.345 if "hvt" in group or "high" in group else 0.30
        key = vt, stack
        if key not in factors:
            result = np.empty(6)
            if model(target, source_v, vdd, vt, stack, _p(result)):
                raise ValueError(f"invalid Cryo-CMOS model inputs for {name}")
            factors[key] = float(result[2]), float(result[3])
        delay, leakage = factors[key]
        pins = {}
        for p, pin in cell.pins.items():
            arcs = []
            for arc in pin.arcs:
                tables = {}
                for kind, tab in arc.tables.items():
                    tables[kind] = Table([v * delay for v in tab.idx1],
                                         [v * delay for v in tab.idx2] if kind.endswith("_constraint") else tab.idx2,
                                         [[v * delay for v in row] for row in tab.values])
                arcs.append(replace(arc, tables=tables))
            pins[p] = replace(pin, arcs=arcs)
        cells[name] = replace(cell, pins=pins, leakage=cell.leakage * leakage * leak_unit)
    used = replace(lib, name=f"{lib.name}@{target:g}K-{vdd:g}V", voltage=vdd, leakage_unit="1nW", cells=cells)
    return used, wire, {"temperature_K": target, "voltage_V": vdd, "liberty_source_temperature_K": source,
                        "model": "characterized Liberty" if measured else "analytic EKV screening model",
                        "model_reference_vth_shift_V": None if measured else float(default[0]),
                        "model_reference_mobility_ratio": None if measured else float(default[1]),
                        "wire_cap_scale": wire[0], "wire_resistance_scale": wire[1],
                        "excluded_cells": excluded, "power_first": options.power_first}


def python_wires(lib, cons, wire, parasitics):
    cap, res = wire
    if parasitics is not None:
        return lib, cons, {n: (c * cap, d * cap * res) for n, (c, d) in parasitics.items()}
    if cons.wire_model == "flat":
        wire_load = {"cap": WIRE_CAP_PER_FANOUT * cap, "slope": 1, "fanout_length": {1: 1}}
        return replace(lib, wire_loads={"cryo_flat": wire_load}, default_wire_load="cryo_flat"), replace(
            cons, wire_model="liberty", wire_load_name="cryo_flat"), None
    if cons.wire_model == "liberty":
        lib = replace(lib, wire_loads={n: {**v, "cap": v["cap"] * cap} for n, v in lib.wire_loads.items()})
    return lib, cons, None


def objective(lib, period):
    out = np.empty(3)
    fn = _kernel("evo_cryo_objective", [C.c_double, C.c_double, C.c_void_p])
    if fn(lib.voltage, period, _p(out)):
        raise ValueError("Cryo-CMOS power optimization needs a positive cycle period")
    return tuple(map(float, out))


def map_power(aig, lib, name, period, target, wire_cap):
    tm = TechMapper(lib, "delay")
    return native.map_netlist(tm, aig, name, "clk", cryo_power=(*objective(lib, period), target, wire_cap))


def power_cover(lib, nat, ml, tm, areas, policy):
    dyn, map_weight, _, target, wire_cap = policy
    vp, i32, f64 = C.c_void_p, C.c_int, C.c_double
    caps = np.zeros((len(ml.cells), 6))
    for i, cell in enumerate(ml.cells):
        caps[i, :min(6, len(cell.input_pins))] = [cell.pins[p].capacitance for p in cell.input_pins[:6]]
    # Liberty leakage is reported in nW by the flat flow. A small weight keeps
    # the objective focused on switching capacitance at the requested rate.
    leak = np.asarray([cell.leakage * 0.0001 for cell in ml.cells])
    _kernel("evo_maplib_set_power", [vp, i32, vp, vp], None)(ml.h, len(ml.cells), _p(caps), _p(leak))
    alpha = np.empty(nat.info()["size"], np.float32)
    _kernel("evo_aig_activity", [vp, i32, f64, i32, C.c_uint64, vp], None)(nat.h, 8, 0.5, 0, 12345, _p(alpha))
    fn = _kernel("evo_map_pw", [vp, vp, vp, i32, i32, i32, f64, f64, i32, vp, f64, f64, f64, f64], vp)
    frontier = 6 if alpha.size <= 50_000 else 0
    return fn(ml.h, nat.h, _p(areas), 1, tm.max_cuts, tm.recovery_passes, 0.0, target, frontier,
              _p(alpha), dyn, wire_cap, map_weight, 0.0)


def size_power(nl, lib, cons, wire, target, parasitics=None):
    flat = FlatSta(nl, lib, cons, batch_wire=True, cryo_wire=wire, parasitics=parasitics)
    rng = random.Random(15)
    samples = [[rng.getrandbits(64) for _ in range(max(1, len(nl.inputs)))] for _ in range(24)]
    toggles = native.netlist_toggles(nl, lib, samples, 64)
    alpha = np.zeros(flat.nets, np.float32)
    for net, count in toggles.items():
        if net in flat.ids:
            alpha[flat.ids[net]] = count / (23 * 64)
    info = np.zeros(9)
    types = flat.type.copy()
    dyn, _, weight = objective(lib, cons.period)
    vp, i32, f64 = C.c_void_p, C.c_int, C.c_double
    fn = _kernel("evo_size_pw", [vp, vp, vp, f64, f64, f64, f64, f64, i32, f64,
                                 i32, i32, f64, f64, vp, f64, f64, f64, vp])
    if fn(flat.tl.h, flat.h, _p(types), cons.period, cons.uncertainty, cons.input_transition,
          flat.wire_cap, target, 12, 5.0, 0, 1, 2.0, 1.0, _p(alpha), dyn, 0.0001, weight, _p(info)):
        raise ValueError("combinational loop in cryogenic sizing")
    for cell, i in zip(flat.comb, types):
        cell.type = flat.tl.cell_names[i]
    return {"swaps": int(info[5]), "min_period_before_ns": float(info[0]),
            "min_period_after_ns": float(info[1]), "target_met": bool(info[8])}


def pulse_ports(nl, options):
    if options.ports:
        matched = [_glob(pattern, nl.outputs) for pattern in options.ports]
        if any(not group for group in matched):
            raise ValueError("each --pulse-ports pattern must match at least one output")
        return sorted({p for group in matched for p in group})
    return [p for p in nl.outputs if re.search(r"(?:^|_)(?:pulse|readout|qubit)(?:_|\[|$)", p, re.I)]


def pulse_cone(nl, lib, ports, *, protect=False):
    if not ports:
        return [], []
    drivers = nl.drivers(lib)
    nets, cells = set(), {}
    todo = list(ports)
    while todo:
        net = nl.resolve(todo.pop())
        if net in nets or net in (CONST0, CONST1):
            continue
        nets.add(net)
        if net not in drivers:
            continue
        cell = drivers[net][0]
        cells[cell.name] = cell
        model = lib.cells[cell.type]
        if not model.is_ff:
            todo.extend(cell.pins[p] for p in model.input_pins)
    if protect:
        for cell in cells.values():
            cell.attributes = tuple(dict.fromkeys((*cell.attributes, *PROTECT_CLOCK)))
    return sorted(nets), sorted(cells)


def pulse_edges(nl, lib, cons, wire, ports, parasitics=None):
    flat = FlatSta(nl, lib, cons, batch_wire=True, parasitics=parasitics, cryo_wire=wire)
    nets = np.asarray([flat.ids[nl.resolve(p)] for p in ports], np.int32)
    edges, wns = np.empty((len(ports), 4)), C.c_double()
    vp, f64 = C.c_void_p, C.c_double
    fn = _kernel("evo_sta_pulse_edges", [vp, vp, vp, f64, f64, f64, f64, C.c_int, vp, vp, C.POINTER(f64)])
    rc = fn(flat.tl.h, flat.h, _p(flat.type), cons.period, cons.uncertainty, cons.input_transition,
            flat.wire_cap, len(ports), _p(nets), _p(edges), C.byref(wns))
    if rc == 1:
        raise ValueError("combinational loop in cryogenic pulse timing")
    return (None if rc == 2 else edges), wns.value


def _skew(edges):
    return float(max(np.max(edges[:, 2:], axis=0) - np.min(edges[:, :2], axis=0)))


def balance_pulses(nl, lib, cons, wire, ports, limit_ps, parasitics=None):
    if not ports:
        return 0
    edges, wns = pulse_edges(nl, lib, cons, wire, ports, parasitics)
    if edges is None or _skew(edges) * 1000 < limit_ps:
        return 0
    buffers = []
    for cell in lib.combinational_cells():
        if len(cell.input_pins) != 1 or len(cell.output_pins) != 1 or cell.truth_table() != 2:
            continue
        ip, op = cell.input_pins[0], cell.output_pins[0]
        arc = _arcs_for(cell, op, ip)
        if arc and {"cell_rise", "cell_fall"} <= arc.tables.keys():
            buffers.append((cell.area, cell.name, ip, op))
    buffers.sort()
    names = _names(nl)
    added = 0
    for _ in range(min(64, 4 * len(ports))):
        spread = np.max(edges[:, 2:], axis=0) - np.min(edges[:, :2], axis=0)
        limiting = int(np.argmax(spread))
        fastest = np.flatnonzero(np.isclose(edges[:, limiting], np.min(edges[:, limiting]), atol=1e-9, rtol=0))
        best = None
        for _, kind, ip, op in buffers:
            # Try the tied fastest branches together. Delaying only one of
            # them would leave the same worst-case skew until the others move.
            targets = [ports[i] for i in fastest]
            if any(nl.resolve(p) == p for p in targets):
                continue  # mapped synthesis outputs use aliases; preserve direct physical drivers
            old = {p: nl.aliases[p] for p in targets}
            new = {p: NCell(next(names), kind, {ip: nl.resolve(p), op: next(names)}, PROTECT_CLOCK) for p in targets}
            nl.cells.extend(new.values())
            nl.aliases.update((p, cell.pins[op]) for p, cell in new.items())
            try:
                trial, trial_wns = pulse_edges(nl, lib, cons, wire, ports, parasitics)
            finally:
                del nl.cells[-len(new):]
                nl.aliases.update(old)
            if trial is None or trial_wns < min(wns, 0) - 1e-9:
                continue
            score = _skew(trial)
            if score < _skew(edges) - 1e-9 and (best is None or score < best[0]):
                best = score, new, op, trial, trial_wns
        if best is None:
            break
        score, new, op, edges, wns = best
        nl.cells.extend(new.values())
        nl.aliases.update((p, cell.pins[op]) for p, cell in new.items())
        added += len(new)
        if score * 1000 < limit_ps:
            break
    return added


def timing_report(nl, lib, cons, wire, options, ports, parasitics=None):
    sta = analyze_native(nl, lib, cons, batch_wire=True, parasitics=parasitics, cryo_wire=wire)
    result = {"native_wns_ns": sta.wns, "native_min_period_ns": sta.min_period, "setup_met": sta.wns >= -1e-9,
              "pulse_jitter_max_ps": options.jitter_ps, "pulse_ports": ports,
              "pulse_status": "no selected outputs", "pulse_skew_ps": None}
    if ports:
        edges, _ = pulse_edges(nl, lib, cons, wire, ports, parasitics)
        if edges is None:
            result["pulse_status"] = "untimed"
        else:
            skew = _skew(edges) * 1000
            result.update(pulse_skew_ps=skew, pulse_status="MET" if skew < options.jitter_ps else "VIOLATED",
                          pulse_arrivals_ns=dict(zip(ports, edges.tolist())))
    return result


def thermal_report(power, channels):
    # Channel attribution requires a physical power-domain assignment. Use
    # the total as the conservative upper bound for any individual channel.
    mw = power["total_uW"] / 1000.0
    return {"total_power_mW": mw, "channel_power_upper_bound_mW": mw, "pulse_outputs": channels,
            "channel_budget_mW": 10.0, "channel_budget_met": mw < 10.0}


def write_constraints(path, nl, lib, report):
    from evohdl.eda.lec import bus_verilog

    ports = report["pulse_ports"]
    if not ports:
        return {}
    root = Path(path)
    sdc, defs = root.with_suffix(".cryo.sdc"), root.with_suffix(".cryo.def")
    raw, _ = pulse_cone(nl, lib, ports)
    names = {}
    bus_verilog(nl, lib, net_names=names)
    sinks = nl.fanouts(lib)
    drivers = nl.drivers(lib)
    physical_ports = {}
    for p in nl.inputs + nl.outputs:
        physical_ports.setdefault(nl.resolve(p), []).append(p)
    # DEF overlay, with unrouted connectivity and a ground shield request.
    # The physical flow supplies placement, routing layers and the VSS tie.
    records = []
    shielded = []
    for n in raw:
        connections = []
        nports = physical_ports.get(n, [])
        if n in drivers:
            cell, pin = drivers[n]
            connections.append(f"( {cell.name} {pin} )")
        connections.extend(f"( PIN {p} )" for p in nports)
        connections.extend(f"( {cell.name} {pin} )" for cell, pin in sinks.get(n, []))
        if connections:
            name = nports[0] if nports else names.get(n, n)
            shielded.append(name)
            records.append(f"- {name} {' '.join(connections)} + SHIELDNET VSS ;")
    defs.write_text("\n".join(["VERSION 5.8 ;", 'DIVIDERCHAR "/" ;', 'BUSBITCHARS "[]" ;',
                               f"DESIGN {nl.name} ;", "SPECIALNETS 1 ;", "- VSS + USE GROUND ;", "END SPECIALNETS",
                               f"NETS {len(records)} ;", *records, "END NETS", "END DESIGN", ""]), encoding="utf-8")
    cells = report["protected_cells"]
    delay = report.get("pulse_arrivals_ns", {})
    lines = ["# Cryo-CMOS pulse constraints, time unit ns",
             "if {[llength [info commands set_cmd_units]]} {set_cmd_units -time ns} else {set_units -time ns}",
             f"set evohdl_pulse_ports {{{' '.join(ports)}}}",
             f"set evohdl_shield_nets {{{' '.join(shielded)}}}", "set evohdl_shield_reference VSS"]
    if cells:
        lines.append(f"if {{[llength [info commands set_dont_touch]]}} {{set_dont_touch [get_cells {{{' '.join(cells)}}}]}}")
    if delay:
        for edge, label in enumerate(("rise", "fall")):
            latest = max(arr[2 + edge] for arr in delay.values())
            earliest = latest - report["pulse_jitter_max_ps"] / 1000
            lines += [f"set_max_delay {latest:.9g} -{label} -to [get_ports $evohdl_pulse_ports]",
                      f"set_min_delay {earliest:.9g} -{label} -to [get_ports $evohdl_pulse_ports]"]
    sdc.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"pulse_sdc": str(sdc), "pulse_def": str(defs)}
