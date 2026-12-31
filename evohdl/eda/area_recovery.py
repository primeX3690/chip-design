"""Transactional post-map area recovery on flat, characterized timing views."""
from __future__ import annotations

import ctypes as C
from dataclasses import replace
from itertools import permutations
from math import inf

import numpy as np

from evohdl.eda import native
from evohdl.eda.cec import combinational_equiv, sequential_equiv_matched
from evohdl.eda.native_sta import FlatSta, _p
from evohdl.eda.liberty import LibCell, LibertyError, _FuncParser, eval_function
from evohdl.eda.netlist import NCell
from evohdl.eda.power_opt import _async_controls, _banks, _enable_pin, _hold, _mbff, _names, _same_async_timing, cycle_view
from evohdl.eda.sta import _arcs_for, analyze, estimate_power, net_loads

MAX_FLAT_CELLS = 250_000
_ARC_TABLES = {"cell_rise", "cell_fall", "rise_transition", "fall_transition"}
_VP = C.c_void_p
_DOUBLE = C.c_double


def _native(name, args):
    fn = getattr(native.load(), name, None)
    if fn is None:
        raise native.Unsupported("rebuild the native kernel for area recovery")
    fn.argtypes, fn.restype = args, C.c_int
    return fn


def _smallest_limit(*values):
    return min((v for v in values if v is not None), default=inf)


def _library_limits(lib, names):
    hold, cap, slew = [], [], []
    for name in names:
        cell = lib.cells[name]
        outputs = [cell.pins[p] for p in cell.output_pins]
        cap.append(_smallest_limit(lib.default_max_capacitance, *(p.max_capacitance for p in outputs)))
        slew.append(_smallest_limit(lib.default_max_transition, *(p.max_transition for p in outputs)))
        hold.append(_flop_hold(cell) if cell.is_ff and {"D", "Q"} <= cell.pins.keys() else inf)
    return np.asarray(hold), np.asarray(cap), np.asarray(slew)


def _electrical(lib, physical):
    sink_slew = {}
    for c in physical.cells:
        for pin in lib.cells[c.type].input_pins:
            net = physical.resolve(c.pins[pin])
            sink_slew[net] = _smallest_limit(sink_slew.get(net), lib.cells[c.type].pins[pin].max_transition)
    return sink_slew


def _flop_hold(cell):
    if cell.ff_clocked_on not in (None, "CLK"):
        return inf
    launch = _arcs_for(cell, "Q", "CLK")
    if launch is None or launch.timing_type != "rising_edge" or not _ARC_TABLES <= launch.tables.keys():
        return inf
    if not any(a.timing_type == "setup_rising" and a.related_pin == "CLK" and
               {"rise_constraint", "fall_constraint"} <= a.tables.keys() for a in cell.pins["D"].arcs):
        return inf
    return _hold(cell)


class RecoveryTiming:
    def __init__(self, physical, timing, lib, cons):
        # Bring the complete physical pin and wire loads into the data timing
        # view, including control pins and the shared pins of a real bank.
        self.flat = flat = FlatSta(timing, lib, replace(cons, wire_model="none"), keep_ids=True)
        modeled = {}
        for c in timing.cells:
            cell = lib.cells[c.type]
            for pin in ["D"] if cell.is_ff else cell.input_pins:
                net = timing.resolve(c.pins[pin])
                modeled[net] = modeled.get(net, 0) + cell.pins[pin].capacitance
        loads = net_loads(physical, lib, cons)
        output_loads = {}
        for port in timing.outputs:
            net = timing.resolve(port)
            output_loads[net] = output_loads.get(net, 0) + cons.load.get(port, cons.default_load)
        extra = np.zeros(flat.nets)
        for net, idx in flat.ids.items():
            extra[idx] = loads.get(net, 0) - modeled.get(net, 0) - output_loads.get(net, 0)
        native.load().evo_batch_wire_cap.argtypes = [_VP] * 2
        native.load().evo_batch_wire_cap.restype = None
        native.load().evo_batch_wire_cap(flat.h, _p(extra))
        self.flops = [c for c in timing.cells if lib.cells[c.type].is_ff]
        holds = np.asarray([_flop_hold(lib.cells[c.type]) for c in self.flops])
        _, cap, slew = _library_limits(lib, flat.tl.cell_names)
        sinks = _electrical(lib, physical)
        sink_limits = np.full(flat.nets, inf)
        for net, limit in sinks.items():
            if net in flat.ids:
                sink_limits[flat.ids[net]] = limit
        self.args = (flat.tl.h, flat.h, cons.period, cons.uncertainty, cons.input_transition, 0.0,
                     _p(holds), _p(cap), _p(slew), _p(sink_limits))
        self._keep = holds, cap, slew, sink_limits

    def check(self, inherited=None, *, endpoints=False, critical=False):
        report = np.zeros(4)
        signature = [_VP] * 2 + [_DOUBLE] * 4 + [_VP] * 5
        details = getattr(native.load(), "evo_area_check_detailed", None)
        self.electrical = None
        if details is None:
            status = _native("evo_area_check", signature)(*self.args, _p(report))
            return status == 0, report
        rows = np.zeros((self.flat.nets, 5))
        if endpoints or critical:
            self.hold_slack = np.full(len(self.flops), inf)
            self.setup_slack = np.full(len(self.flat.comb), inf)
            self.critical = np.zeros(len(self.flat.comb), np.uint8)
            check = _native("evo_area_endpoints", [*signature, *([_VP] * 4)])
            status = check(*self.args, _p(report), _p(rows), _p(self.hold_slack),
                           _p(self.setup_slack) if critical else None, _p(self.critical) if critical else None)
            if status == 0 and (report[0] < 0 or report[2] < 0 or report[3]):
                status = 3
        else:
            check = _native("evo_area_check_detailed", [*signature, _VP])
            status = check(*self.args, _p(report), _p(rows))
        if status not in (0, 3):
            return False, report
        nets = list(self.flat.ids)
        types = self.flat.tl.cell_names
        self.electrical = {}
        for i in np.flatnonzero(rows[:, 0]):
            driver, load, slew, cap_limit, slew_limit = rows[i]
            self.electrical[nets[i]] = types[int(driver) - 2] if driver > 1 else None, load, slew, cap_limit, slew_limit
        if inherited is None:
            return status == 0, report
        return report[0] >= 0 and report[2] >= 0 and self.electrical_safe(inherited), report

    def electrical_safe(self, inherited):
        for net, (_, load, slew, cap_limit, slew_limit) in self.electrical.items():
            previous = inherited.get(net)
            if (previous is None or load - cap_limit > max(0.0, previous[1] - previous[3]) + 1e-12
                    or slew - slew_limit > max(0.0, previous[2] - previous[4]) + 1e-12):
                return False
        return True


def _cell_models(lib, flat, netlist):
    tables = np.zeros(len(flat.tl.cell_names), np.uint64)
    usable = np.zeros(len(tables), np.uint8)
    for cell in lib.combinational_cells():
        if (len(cell.output_pins) != 1 or len(cell.input_pins) > 6 or cell.area <= 0
                or cell.name in netlist.macro_verilog):
            continue
        out = cell.output_pins[0]
        if any((arc := _arcs_for(cell, out, p)) is None or not _ARC_TABLES <= arc.tables.keys()
               for p in cell.input_pins):
            continue
        index = flat.tl.cidx[cell.name]
        tables[index] = cell.truth_table()
        usable[index] = 1
    return tables, usable


def _locked(physical, flat, lib, usable):
    frozen = set()
    graph_cells = {c.name for c in flat.comb}
    for c in physical.cells:
        cell = lib.cells[c.type]
        if c.attributes or c.type in physical.macro_verilog or cell.clock_gate or cell.scan_clock_gate or cell.latch:
            frozen.update(physical.resolve(net) for net in c.pins.values())
        elif c.name not in graph_cells:
            frozen.update(physical.resolve(c.pins[p]) for p in cell.input_pins if p != "D")
    for c, typ in zip(flat.comb, flat.type):
        if not usable[typ]:
            frozen.update(physical.resolve(net) for net in c.pins.values())
    driver = {c.pins[lib.cells[c.type].output_pins[0]]: c for c in flat.comb}
    pending = list(frozen)
    for net in pending:
        if (cell := driver.get(net)) is None:
            continue
        for pin in lib.cells[cell.type].input_pins:
            source = physical.resolve(cell.pins[pin])
            if source not in frozen:
                frozen.add(source)
                pending.append(source)
    locked = np.asarray([bool(c.attributes) or not usable[typ] or
                         c.pins[lib.cells[c.type].output_pins[0]] in frozen
                         for c, typ in zip(flat.comb, flat.type)], np.uint8)
    mask = np.asarray([net in frozen for net in flat.ids], np.uint8)
    return locked, mask


def _logic_edits(physical, timing, rt, lib, mode, *, protected=(), roots=None, target=0.0):
    flat = rt.flat
    tables, usable = _cell_models(lib, flat, physical)
    locked, frozen = _locked(physical, flat, lib, usable)
    for i, c in enumerate(flat.comb):
        if c.name in protected:
            locked[i] = 1
            for net in c.pins.values():
                frozen[flat.ids[physical.resolve(net)]] = 1
    types = flat.type.copy()
    pins = np.zeros((len(types), 6), np.int32)
    aliases = np.arange(flat.nets, dtype=np.int32)
    counts = np.zeros(2, np.int32)
    symbol = {"downsize": "evo_area_downsize", "upsize": "evo_area_accelerate",
              "switching": "evo_area_reduce_switching"}.get(mode)
    if symbol:
        fn = _native(symbol, [_VP] * 2 + [_DOUBLE] * 4 + [_VP] * 6 + [_DOUBLE, _VP])
        counts[0] = fn(*rt.args, _p(locked), _p(usable), target if mode == "upsize" else 0.05, _p(types))
        if counts[0] < 0:
            raise native.Unsupported("native area recovery could not time the sizing graph")
    else:
        mask = None if roots is None else np.asarray([c.name in roots for c in flat.comb], np.uint8)
        fn = _native("evo_area_logic_batch", [_VP] * 2 + [C.c_int] + [_VP] * 9)
        if fn(flat.tl.h, flat.h, int(mode == "odc"), _p(tables), _p(usable), _p(locked),
              _p(frozen), _p(types), _p(pins), _p(aliases), _p(counts), None if mask is None else _p(mask)):
            raise native.Unsupported("native mapped recovery could not build the graph")
    names = list(flat.ids)
    netmap = {name: names[idx] for name, idx in zip(names, aliases) if name != names[idx]}
    edits = {}
    for i, (c, index) in enumerate(zip(flat.comb, types)):
        if index < 0:
            edits[c.name] = None
        elif symbol:
            if index != flat.type[i]:
                edits[c.name] = replace(c, type=flat.tl.cell_names[index])
        elif not locked[i]:
            cell = lib.cells[flat.tl.cell_names[index]]
            old_out = lib.cells[c.type].output_pins[0]
            connections = {p: names[idx] for p, idx in zip(cell.input_pins, pins[i])}
            connections[cell.output_pins[0]] = c.pins[old_out]
            if cell.name != c.type or connections != c.pins:
                edits[c.name] = replace(c, type=cell.name, pins=connections)

    def update(nl):
        cells = []
        for c in nl.cells:
            if c.name in edits:
                if edits[c.name] is not None:
                    cells.append(edits[c.name])
                continue
            cell = lib.cells[c.type]
            new_pins = {p: netmap[nl.resolve(c.pins[p])] for p in cell.input_pins
                        if nl.resolve(c.pins[p]) in netmap}
            cells.append(replace(c, pins={**c.pins, **new_pins}) if new_pins else c)
        changed_aliases = {port: netmap[nl.resolve(port)] for port in (*nl.aliases, *nl.outputs)
                           if nl.resolve(port) in netmap}
        return replace(nl, cells=cells, aliases={**nl.aliases, **changed_aliases})

    return update(physical), update(timing), tuple(int(n) for n in counts)


def _delay_buffers(physical, rt, lib):
    tables, usable = _cell_models(lib, rt.flat, physical)
    return sorted((lib.cells[name] for name, tt, ok in zip(rt.flat.tl.cell_names, tables, usable)
                   if ok and tt == 2 and len(lib.cells[name].input_pins) == 1 and "__lpflow_" not in name),
                  key=lambda cell: (cell.area, cell.leakage, cell.name))


def _buffer_branches(physical, timing, requests, buffer, names):
    placed, physical_pins, timing_pins = [], {}, {}
    for source, pins, timed_pins in requests:
        net = next(names)
        placed.append(NCell(next(names), buffer.name, {buffer.input_pins[0]: source, buffer.output_pins[0]: net}))
        for target, edits in ((physical_pins, pins), (timing_pins, timed_pins)):
            for inst, pin in edits:
                target.setdefault(inst, {})[pin] = net

    def update(nl, edits):
        cells = [replace(c, pins={**c.pins, **edits[c.name]}) if c.name in edits else c for c in nl.cells]
        return replace(nl, cells=[*cells, *placed])

    return update(physical, physical_pins), update(timing, timing_pins)


def _hold_branches(physical, lib, rt):
    pins = {}
    for c in physical.cells:
        cell = lib.cells[c.type]
        if not cell.is_ff or c.attributes or c.type in physical.macro_verilog:
            continue
        data = "D" if "D" in cell.input_pins else (cell.ff_next_state or "").lstrip("!")
        if data not in cell.input_pins:
            continue
        for pin in cell.output_pins:
            if pin in c.pins:
                pins[c.pins[pin], physical.resolve(c.pins[data])] = (c.name, data)
    branches = {}
    for flop, slack in zip(rt.flops, rt.hold_slack):
        source = physical.resolve(flop.pins["D"])
        key = pins.get((flop.pins["Q"], source))
        if key is None or flop.attributes:
            continue
        if key not in branches:
            branches[key] = (inf, source, [])
        worst, _, lanes = branches[key]
        lanes.append((flop.name, "D"))
        branches[key] = min(slack, worst), source, lanes
    return [(source, [key], lanes) for key, (slack, source, lanes) in
            sorted(branches.items(), key=lambda item: (item[1][0], item[0])) if slack < 0]


def fix_hold_violations_first(physical, timing, rt, lib, cons, baseline, inherited):
    """Delay just the failing capture branches, including both timing views of Q/QN."""
    buffers = _delay_buffers(physical, rt, lib)
    if not buffers:
        return physical, timing, 0
    count = trials = 0
    for _ in range(4):
        bad = rt.hold_slack < 0
        if not np.any(bad):
            break
        branches = _hold_branches(physical, lib, rt)
        if not branches:
            break
        names = _names(replace(physical, cells=[*physical.cells, *rt.flops]))
        # Try the complete set first. If it cannot pass, retry smaller groups
        # so protected endpoints or conflicting electrical loads do not hide other repairs.
        pending = [branches]
        next_rt = None
        while pending and trials < 64:
            group = pending.pop()
            for buffer in buffers[:8]:
                if trials >= 64:
                    break
                trials += 1
                candidate, view = _buffer_branches(physical, timing, group, buffer, names)
                trial = RecoveryTiming(candidate, view, lib, cons)
                _, report = trial.check(endpoints=True)
                if (report[0] >= 0 and report[1] <= baseline[1] + 1e-12 and
                        trial.electrical_safe(inherited) and np.all(trial.hold_slack[~bad] >= 0) and
                        np.all(trial.hold_slack[bad] >= rt.hold_slack[bad] - 1e-12) and
                        np.any(trial.hold_slack[bad] > rt.hold_slack[bad] + 1e-12)):
                    next_rt = trial
                    if report[2] >= 0:
                        return candidate, view, count + len(group)
                    break
            if next_rt is not None:
                physical, timing, rt = candidate, view, next_rt
                count += len(group)
                break
            if len(group) > 1:
                half = len(group) // 2
                pending.extend((group[half:], group[:half]))
        if next_rt is None:
            break
    return physical, timing, 0  # Caller commits the repair only once every hold endpoint is safe.


def _critical_splits(physical, rt, lib):
    """Move off-path receivers to a buffered branch of a loaded critical driver."""
    _, usable = _cell_models(lib, rt.flat, physical)
    locked, frozen = _locked(physical, rt.flat, lib, usable)
    slack = dict(zip((c.name for c in rt.flat.comb), rt.setup_slack))
    critical = {c.name for c, marked in zip(rt.flat.comb, rt.critical) if marked}
    sinks = {}
    for c in physical.cells:
        if c.name in critical or slack.get(c.name, -inf) < 0.35 or c.attributes or c.type in physical.macro_verilog:
            continue
        for pin in lib.cells[c.type].input_pins:
            net = physical.resolve(c.pins[pin])
            sinks.setdefault(net, []).append((c.name, pin, lib.cells[c.type].pins[pin].capacitance))
    branches = []
    for c, protected in zip(rt.flat.comb, locked):
        if protected or c.name not in critical or slack[c.name] >= 0.25:
            continue
        net = c.pins[lib.cells[c.type].output_pins[0]]
        loads = sinks.get(net, ())
        if len(loads) >= 2 and not frozen[rt.flat.ids[net]]:
            pins = [(inst, pin) for inst, pin, _ in loads]
            branches.append((slack[c.name], -sum(cap for _, _, cap in loads), net, pins))
    return [(net, pins, pins) for _, _, net, pins in sorted(branches)]


def _overloaded_critical_fanouts(physical, rt, lib):
    _, usable = _cell_models(lib, rt.flat, physical)
    locked, frozen = _locked(physical, rt.flat, lib, usable)
    slack = {c.name: value for c, value, lock in zip(rt.flat.comb, rt.setup_slack, locked) if not lock}
    drivers = physical.drivers(lib)
    branches = []
    for net, fanout in physical.fanouts(lib).items():
        if net not in rt.electrical or net not in drivers or frozen[rt.flat.ids[net]]:
            continue
        driver, _ = drivers[net]
        if driver.attributes or driver.type in physical.macro_verilog:
            continue
        # Keep control pins and register inputs in place. Moving the data
        # receivers can also take load off a launch flop without changing it.
        loads = [(c.name, pin, lib.cells[c.type].pins[pin].capacitance)
                 for c, pin in fanout if c.name in slack]
        if len(loads) < 8:
            continue
        relative_slack = min(slack.get(driver.name, inf), *(slack[inst] for inst, _, _ in loads))
        if relative_slack < 0.25:
            branches.append((relative_slack, net, loads))
    return sorted(branches)[:16]


def _bank_critical_fanouts(branches, capacity):
    requests = []
    for _, net, loads in branches:
        pins, load = [], 0.0
        for inst, pin, cap in loads:
            if pins and load + cap > capacity:
                requests.append((net, pins, pins))
                pins, load = [], 0.0
            pins.append((inst, pin))
            load += cap
        if pins:
            requests.append((net, pins, pins))
    return requests


def recover(physical, lib, timing, functional, cons, *, conflict_limit, pack=True, blocked=None,
            functional_view=None, target_period=0.0):
    """Repair timing before recovering area, with timing and LEC checks at every commit."""
    stats = dict(status="unchanged", downsized=0, buffer_collapses=0, odc_rewrites=0,
                 dead_cells=0, mbff_cells=0, merged_bits=0, lec="unchanged",
                 hold_buffers=0, critical_upsizes=0, critical_splits=0, critical_locked=0, power_swaps=0,
                 area_before=physical.area(lib), cells_before=len(physical.cells), cells_after=len(physical.cells))
    stats["area_after"] = stats["area_before"]
    original = physical, lib, timing, functional
    if blocked is None and max(len(physical.cells), len(timing.cells)) > MAX_FLAT_CELLS:
        blocked = "flat recovery exceeds the 250,000-cell partition limit"
    if blocked:
        stats["status"] = blocked
        return (*original, stats)
    lib = replace(lib, cells=lib.cells.copy())
    try:
        sky130 = "sky130" in lib.name.lower()
        rt = RecoveryTiming(physical, timing, lib, cons)
        _, baseline = rt.check(endpoints=True)
        hold_before = float(baseline[2]) if np.isfinite(baseline[2]) else None
        stats.update(setup_wns_ns=float(baseline[0]), hold_wns_ns=hold_before, hold_wns_before_ns=hold_before,
                     electrical_violations=int(baseline[3]), electrical_violations_before=int(baseline[3]))
        inherited = rt.electrical
        if inherited is None or baseline[0] < 0 or baseline[2] == -inf:
            stats["status"] = "baseline fails setup or lacks hold characterization"
            return (*original, stats)
        domains = {c.pins[roles[2]]: c for c in physical.cells if (roles := lib.cells[c.type].clock_gate)}
        proof_from = functional.to_aig(lib)
        proof_fn = sequential_equiv_matched if proof_from.latches else combinational_equiv
        baseline_sta = analyze(timing, lib, cons)
        power = estimate_power(functional, lib, cons, physical=physical)
        initial_power = power["total_uW"]
        period = baseline[1]
        period_reported = baseline_sta.min_period
        area = stats["area_before"]
        clock_loads = net_loads(physical, lib, cons) if domains else {}

        def measure(candidate, candidate_timing):
            if domains:
                next_loads = net_loads(candidate, lib, cons)
                if any(abs(next_loads.get(net, 0) - clock_loads.get(net, 0)) > 1e-12 for net in domains):
                    return None
            trial = RecoveryTiming(candidate, candidate_timing, lib, cons)
            safe, metrics = trial.check(inherited)
            if not safe or metrics[1] > period + 1e-12:
                return None
            report = analyze(candidate_timing, lib, cons)
            if report.wns < 0 or report.min_period > period_reported + 1e-12:
                return None
            return trial, metrics[1], report.min_period

        def validate(candidate, candidate_timing):
            return measure(candidate, candidate_timing) is not None

        def accept(candidate, candidate_timing, *, phase="recovery"):
            nonlocal physical, timing, functional, area, rt, power, period, period_reported
            new_area = candidate.area(lib)
            if phase == "recovery" and new_area > area + 1e-10:
                return False
            if phase == "acceleration" and new_area > 1.025 * stats["area_before"]:
                return False
            measured = measure(candidate, candidate_timing)
            if measured is None:
                return False
            trial, next_period, next_period_reported = measured
            if phase == "acceleration" and next_period_reported >= period_reported - 1e-5:
                return False
            next_functional = (functional_view(candidate, lib) if functional_view is not None else
                               cycle_view(candidate_timing, lib, domains))
            next_power = estimate_power(next_functional, lib, cons, physical=candidate)
            if phase == "recovery" and (next_power["total_uW"] > power["total_uW"] + 1e-9 or
                                        next_power["dynamic_uW"] > power["dynamic_uW"] + 1e-9):
                return False
            if phase == "acceleration" and next_power["total_uW"] > 1.025 * initial_power:
                return False
            proof = proof_fn(proof_from, next_functional.to_aig(lib), conflict_limit)
            if proof.status != "EQUIVALENT":
                return False
            rt, power, period, period_reported = trial, next_power, min(period, next_period), min(period_reported, next_period_reported)
            physical, timing, functional, area = candidate, candidate_timing, next_functional, new_area
            stats.update(status="applied", lec=proof.status, area_after=area, cells_after=len(candidate.cells))
            return True

        if baseline[2] < 0:
            candidate, view, count = fix_hold_violations_first(physical, timing, rt, lib, cons, baseline, inherited)
            if not count or not accept(candidate, view, phase="hold"):
                stats["status"] = "no timing-safe hold repair found for all failing endpoints"
                return (*original, stats)
            stats["hold_buffers"] = count

        protected = set()
        if sky130:
            _, _ = rt.check(inherited, critical=True)
            protected.update(c.name for c, lock in zip(rt.flat.comb, rt.critical) if lock)
            candidate, view, (count, _) = _logic_edits(physical, timing, rt, lib, "upsize", target=target_period)
            if count and accept(candidate, view, phase="acceleration"):
                stats["critical_upsizes"] = count
            rt.check(inherited, critical=True)
            if period_reported > target_period:
                # Make the load reduction on tied paths in a single trial.
                # A change on just one path can leave the next path at the same period.
                branches = _overloaded_critical_fanouts(physical, rt, lib)
                if branches:
                    names = _names(physical)
                    buffers = [cell for cell in reversed(_delay_buffers(physical, rt, lib))
                               if cell.name.rsplit("__", 1)[-1].startswith(("buf_", "clkbuf_"))]
                    for buffer in buffers[:6]:
                        capacity = buffer.pins[buffer.output_pins[0]].max_capacitance
                        if capacity is None or capacity <= 0:
                            continue
                        requests = _bank_critical_fanouts(branches, 0.6 * capacity)
                        if len(requests) > 64:
                            continue
                        candidate, view = _buffer_branches(physical, timing, requests, buffer, names)
                        if accept(candidate, view, phase="acceleration"):
                            stats["critical_splits"] += len(requests)
                            rt.check(inherited, critical=True)
                            break
            if period_reported > target_period:
                names = _names(physical)
                buffers = _delay_buffers(physical, rt, lib)[:3]
                for branch in _critical_splits(physical, rt, lib)[:12]:
                    for buffer in buffers:
                        candidate, view = _buffer_branches(physical, timing, [branch], buffer, names)
                        if accept(candidate, view, phase="acceleration"):
                            stats["critical_splits"] += 1
                            break
                    if period_reported <= target_period:
                        break
            rt.check(inherited, critical=True)
            protected.update(c.name for c, lock in zip(rt.flat.comb, rt.critical) if lock)
            stats["critical_locked"] = len(protected)

        for mode, key in (("downsize", "downsized"), ("buffer", "buffer_collapses"), ("odc", "odc_rewrites")):
            candidate, candidate_timing, (edits, dead) = _logic_edits(physical, timing, rt, lib, mode, protected=protected)
            if (edits > 0 or dead) and accept(candidate, candidate_timing):
                stats[key] += edits
                stats["dead_cells"] += dead
            elif mode != "downsize" and (edits or dead):
                old_names = [c.name for c in rt.flat.comb if c.name not in protected]
                size = max(16, (len(old_names) + 11) // 12)
                for start in range(0, len(old_names), size):
                    roots = set(old_names[start:start + size])
                    candidate, view, (edits, dead) = _logic_edits(physical, timing, rt, lib, mode,
                                                                 protected=protected, roots=roots)
                    if (edits or dead) and accept(candidate, view):
                        stats[key] += edits
                        stats["dead_cells"] += dead

        if pack and not any(_enable_pin(lib.cells[c.type]) for c in timing.cells if lib.cells[c.type].is_ff):
            for width in (8, 4, 2):
                candidate = replace(physical, macro_verilog=physical.macro_verilog.copy())
                view, banks, bits = _mbff(candidate, lib, cons, {}, _names(candidate), False,
                                          widths=(width,), validate=validate, base_timing=timing)
                if banks and accept(candidate, view):
                    stats["mbff_cells"] += banks
                    stats["merged_bits"] += bits
        if "asap7" in lib.name.lower():
            candidate, view, (count, _) = _logic_edits(physical, timing, rt, lib, "switching")
            if count and accept(candidate, view):
                stats["power_swaps"] = count
        _, final = rt.check(inherited)
        stats.update(setup_wns_ns=float(final[0]), hold_wns_ns=None if not np.isfinite(final[2]) else float(final[2]),
                     electrical_violations=int(final[3]))
    except native.Unsupported as exc:
        stats["status"] = str(exc)
    return physical, lib, timing, functional, stats


def _scan_layout(cell):
    """Read lane muxes from the Liberty next-state functions."""
    if len(cell.sequential) not in (1, 2, 4, 8):
        return None
    clock = cell.sequential[0][1].get("clocked_on")
    controls = _async_controls(cell.sequential[0][1])
    if clock not in cell.input_pins or controls is None:
        return None
    lanes, select = [], None
    occupied_inputs = {clock, *(pin for pin, _ in controls.values())}
    for state, attrs in cell.sequential:
        if not state or attrs.get("clocked_on") != clock or _async_controls(attrs) != controls:
            return None
        outs = [p for p in cell.output_pins if cell.pins[p].function == state[0]]
        if len(outs) != 1 or not attrs.get("next_state"):
            return None
        try:
            parser = _FuncParser(attrs["next_state"])
            args = sorted(set(parser.toks) & set(cell.input_pins))
            if len(args) != 3:
                return None
            expr = parser.parse()
            s, d, si = next((s, d, si) for s, d, si in permutations(args)
                            if eval_function(expr, {s: 0xF0, d: 0xAA, si: 0xCC}, 0xFF) == 0xCA)
        except (KeyError, LibertyError, StopIteration, TypeError):
            return None
        if (select is not None and select != s) or s in occupied_inputs or d in occupied_inputs or si in occupied_inputs:
            return None
        select = s
        occupied_inputs.update((d, si))
        lanes.append((d, si, outs[0]))
    if occupied_inputs | {select} != set(cell.input_pins) or {q for _, _, q in lanes} != set(cell.output_pins):
        return None
    return clock, select, controls, lanes


def _scan_lane(cell, clock, data, output):
    d, q = cell.pins[data], cell.pins[output]
    dp = replace(d, name="D", arcs=[replace(a, related_pin="CLK") for a in d.arcs if a.related_pin == clock])
    qp = replace(q, name="Q", arcs=[replace(a, related_pin="CLK") for a in q.arcs if a.related_pin == clock])
    return LibCell(f"{cell.name}::scan_timing::{data}", 0, pins={
        "CLK": replace(cell.pins[clock], name="CLK"), "D": dp, "Q": qp}, is_ff=True)


def pack_scan(physical, lib, scan, cons):
    """Pack adjacent characterized scan lanes and validate both timing modes."""
    stats = {"scan_mbff_cells": 0, "scan_merged_bits": 0}
    if len(physical.cells) > MAX_FLAT_CELLS:
        return physical, lib, scan, stats
    lib = replace(lib, cells=lib.cells.copy())
    layouts = {c.name: layout for c in lib.cells.values() if (layout := _scan_layout(c))}
    banks = sorted((lib.cells[name] for name, (_, _, _, lanes) in layouts.items() if len(lanes) > 1),
                   key=lambda c: (c.area, c.name))
    if not banks:
        stats["scan_status"] = "library has no supported characterized scan banks"
        return physical, lib, scan, stats
    names = _names(physical)

    def views(nl):
        projected = [[], []]
        for inst in nl.cells:
            cell = lib.cells[inst.type]
            if cell.clock_gate or cell.scan_clock_gate:
                continue
            if inst.type not in layouts:
                for cells in projected:
                    cells.append(inst)
                continue
            clock, _, _, lanes = layouts[inst.type]
            for d, si, q in lanes:
                for pos, pin in enumerate((d, si)):
                    lane = _scan_lane(cell, clock, pin, q)
                    lib.cells.setdefault(lane.name, lane)
                    projected[pos].append(NCell(f"{inst.name}:{q}", lane.name, {
                        "CLK": inst.pins[clock], "D": inst.pins[pin], "Q": inst.pins[q]}))
        return tuple(replace(nl, cells=cells) for cells in projected)

    try:
        baseline = [RecoveryTiming(physical, view, lib, cons).check() for view in views(physical)]
    except (native.Unsupported, KeyError) as exc:
        stats["scan_status"] = str(exc)
        return physical, lib, scan, stats
    if not all(ok for ok, _ in baseline):
        stats["scan_status"] = "baseline scan data or shift timing fails recovery checks"
        return physical, lib, scan, stats

    by_name = {c.name: c for c in physical.cells}
    chains = [{**chain, "cells": [step.copy() for step in chain["cells"]]} for chain in scan["chains"]]
    current = physical
    clock_gates = {physical.resolve(c.pins[roles[2]]) for c in physical.cells
                   if (roles := lib.cells[c.type].scan_clock_gate or lib.cells[c.type].clock_gate)}
    for chain in chains:
        steps = chain["cells"]
        for width in (8, 4, 2):
            choices = [bank for bank in banks if len(layouts[bank.name][3]) == width]
            if not choices:
                continue
            classes = {}
            rows = []
            prev = None
            run = 0
            for step in steps:
                source = by_name.get(step["instance"])
                layout = layouts.get(source.type) if source and not source.attributes else None
                key = None
                if layout and len(layout[3]) == 1 and source.type not in physical.macro_verilog:
                    clock, select, resets, _ = layout
                    key = (source.type, physical.resolve(source.pins[clock]), physical.resolve(source.pins[select]),
                           *(physical.resolve(source.pins[pin]) for pin, _ in resets.values()))
                if key is None or key != prev:
                    run += 1
                rows.append(classes.setdefault(run, len(classes)))
                prev = key
            for group in _banks(rows, widths=width, area_recovery=True):
                old = [by_name[steps[i]["instance"]] for i in group]
                if any(c.attributes for c in old):
                    continue
                source = lib.cells[old[0].type]
                old_clk, old_se, old_ctrl, [(old_d, old_si, old_q)] = layouts[source.name]
                for bank in choices:
                    clock, select, ctrl, lanes = layouts[bank.name]
                    if bank.area >= width * source.area or bank.leakage > width * source.leakage:
                        continue
                    if {r: pol for r, (_, pol) in old_ctrl.items()} != {r: pol for r, (_, pol) in ctrl.items()}:
                        continue
                    if ctrl and (old_clk != "CLK" or old_q != "Q" or any(
                        not _same_async_timing(source, bank, width, clock, [(d, q) for d, _, q in lanes],
                                               old_ctrl[r][0], p) for r, (p, _) in ctrl.items()
                    )):
                        continue
                    clk_net = physical.resolve(old[0].pins[old_clk])
                    cap = bank.pins[clock].capacitance
                    old_cap = width * source.pins[old_clk].capacitance
                    if cap > old_cap or (clk_net in clock_gates and abs(cap - old_cap) > 1e-12):
                        continue
                    pins = {clock: old[0].pins[old_clk], select: old[0].pins[old_se]}
                    pins.update({p: old[0].pins[old_ctrl[r][0]] for r, (p, _) in ctrl.items()})
                    for inst, (d, si, q) in zip(old, lanes):
                        pins.update({d: inst.pins[old_d], si: inst.pins[old_si], q: inst.pins[old_q]})
                    name = next(names)
                    removed = {c.name for c in old}
                    trial = replace(current, cells=[c for c in current.cells if c.name not in removed] +
                                    [NCell(name, bank.name, pins)])
                    # The per-lane mux proof plus unchanged D, SI, Q and controls
                    # preserves both next-state functions and serial connectivity.
                    reports = [RecoveryTiming(trial, view, lib, cons).check() for view in views(trial)]
                    if not all(ok and result[1] <= base[1] + 1e-12 for (ok, result), (_, base) in zip(reports, baseline)):
                        continue
                    ref_power = estimate_power(views(current)[0], lib, cons, physical=current)["total_uW"]
                    if estimate_power(views(trial)[0], lib, cons, physical=trial)["total_uW"] > ref_power + 1e-9:
                        continue
                    current = trial
                    for idx, (_, si, q) in zip(group, lanes):
                        steps[idx].update(instance=name, si=si, so=q)
                    stats["scan_mbff_cells"] += 1
                    stats["scan_merged_bits"] += width
                    break
    if stats["scan_mbff_cells"]:
        cells = {c.name: c for c in current.cells}
        for chain in chains:
            upstream = chain["scan_in"]
            for step in chain["cells"]:
                inst = cells[step["instance"]]
                if current.resolve(inst.pins[step["si"]]) != current.resolve(upstream):
                    raise ValueError("area recovery changed scan-chain connectivity")
                upstream = inst.pins[step["so"]]
            if current.resolve(chain["scan_out"]) != current.resolve(upstream):
                raise ValueError("area recovery changed a scan-out connection")
        scan = {**scan, "chains": chains}
    return current, lib, scan, stats
