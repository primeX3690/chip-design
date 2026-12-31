"""Electro-thermal screening on DEF placement and instance-local STA derates."""
from __future__ import annotations

import ctypes as C
import json
import math
import random
from collections import defaultdict, deque
from dataclasses import dataclass, fields
from pathlib import Path

import numpy as np

from evohdl.eda import native
from evohdl.eda.liberty import _unit_scale
from evohdl.eda.native_sta import FlatSta, _p, analyze_native
from evohdl.eda.netlist import CONST0
from evohdl.eda.phys_aware import read_def
from evohdl.eda.sta import WIRE_CAP_PER_FANOUT


@dataclass(frozen=True)
class PackageModel:
    ambient_c: float = 25.0
    sheet_ohms: float = 0.1
    bump_ohms: float = 0.05
    tier_ohms: float = 0.04
    tile_decap_pf: float = 20.0
    silicon_w_mk: float = 120.0
    thickness_um: float = 50.0
    interface_w_m2k: float = 15_000.0
    voltage_delay_exponent: float = 1.3
    thermal_delay_per_k: float = 0.002


def _package(config):
    data = json.loads(Path(config).read_text()) if config else {}
    if not isinstance(data, dict):
        raise ValueError("package model must be a JSON object")
    layers = data.pop("instance_layers", {})
    known = {f.name for f in fields(PackageModel)}
    if data.keys() - known or any(type(value) not in (int, float) for value in data.values()):
        raise ValueError("package model contains an unknown or nonnumeric coefficient")
    package = PackageModel(**data)
    if any(not math.isfinite(getattr(package, f.name)) for f in fields(package)) or package.ambient_c < -273.15:
        raise ValueError("non-finite or out-of-range package configuration")
    if any(getattr(package, f.name) <= 0 for f in fields(package) if f.name != "ambient_c"):
        raise ValueError("package model coefficients must be positive")
    if not isinstance(layers, dict) or any(type(z) is not int or not 0 <= z < 16 for z in layers.values()):
        raise ValueError("instance_layers must map placed instance names to integer tiers 0 through 15")
    return package, layers


def _binding(name, types):
    dll = native.load()
    fn = getattr(dll, name, None) if dll else None
    if fn is None:
        raise ValueError("build the native C++17 kernel for multiphysics signoff")
    fn.argtypes, fn.restype = types, C.c_int
    return fn


def _power_samples(nl, lib, cons, tile, count, parasitics, cycles=24):
    from dataclasses import replace
    from evohdl.eda.power_opt import cycle_view

    clock = cons.clock_port or nl.clock
    gates = {nl.resolve(c.pins[g[2]]): c for c in nl.cells if (g := lib.cells[c.type].clock_gate or lib.cells[c.type].scan_clock_gate)}
    gate_names = {c.name for c in gates.values()}
    analysis_cells = [c for c in nl.cells if c.name not in gate_names]
    clock_buffers = defaultdict(list)
    for c in analysis_cells:
        model = lib.cells[c.type]
        if not (model.is_ff or model.latch or model.ff_bank) and len(model.input_pins) == len(model.output_pins) == 1:
            ip, op = model.input_pins[0], model.output_pins[0]
            if model.pins[op].expr is not None and (polarity := model.truth_table()) in (1, 2):
                clock_buffers[nl.resolve(c.pins[ip])].append((nl.resolve(c.pins[op]), polarity))
    if gates:
        # The characterized latch samples its enable at the active edge.
        lib_view = replace(lib, cells=lib.cells.copy())
        gate_view = {n: replace(c, pins=dict(c.pins)) for n, c in gates.items()}
        for c in gate_view.values():
            cell = lib_view.cells[c.type]
            if cell.scan_clock_gate:
                lib_view.cells[c.type] = replace(cell, clock_gate=cell.scan_clock_gate[:3])
        domains = gate_view.copy()
        queue = deque(domains)
        while queue:
            source = queue.popleft()
            for target, polarity in clock_buffers.get(source, ()):
                if polarity == 2 and target not in domains:
                    domains[target] = domains[source]
                    queue.append(target)
        for cell in analysis_cells:
            if lib.cells[cell.type].is_ff:
                clock_pin = cell.pins.get("CLK")
                if (gate := domains.get(nl.resolve(clock_pin))) is not None:
                    domains[clock_pin] = gate
        # Clock levels are implicit in the transition model. Keep the physical
        # tree for load accounting and give its root a cycle-boundary level.
        aliases = {**nl.aliases, **dict.fromkeys(gates, CONST0)}
        sim = cycle_view(replace(nl, cells=analysis_cells, aliases=aliases), lib_view, domains)
    else:
        lib_view, sim = lib, nl
    period_s = cons.period * 1e-9
    to_w = _unit_scale(lib.leakage_unit, {"w": 1, "mw": 1e-3, "uw": 1e-6, "nw": 1e-9, "pw": 1e-12}, 1e-9)
    pin_tiles, pin_nets, weight = [], [], []
    leakage = np.zeros(count)
    for c in nl.cells:
        ctile = tile[c.name]
        cell = lib.cells[c.type]
        leakage[ctile] += cell.leakage * to_w
        for pin in cell.input_pins:
            pin_tiles.append(ctile)
            pin_nets.append(nl.resolve(c.pins[pin]))
            cap = cell.pins[pin].capacitance
            if parasitics is None and cons.wire_model == "flat":
                cap += WIRE_CAP_PER_FANOUT
            weight.append(cap)
        for pin in cell.output_pins:
            net = c.pins[pin]
            if parasitics and net in parasitics:
                pin_tiles.append(ctile)
                pin_nets.append(net)
                weight.append(parasitics[net][0])
    drivers = nl.drivers(lib)
    for port in nl.outputs:
        net = nl.resolve(port)
        if net in drivers:
            pin_tiles.append(tile[drivers[net][0].name]); pin_nets.append(net)
            weight.append(cons.load.get(port, cons.default_load))
    pin_tiles = np.asarray(pin_tiles, dtype=np.intp)
    weights = np.asarray(weight) * lib.voltage ** 2 * 0.5e-12 / period_s
    rng = random.Random(197)
    mask = (1 << 32) - 1
    vectors = {n: (0 if n.endswith("n") or n.endswith("_n") else mask) for n in nl.inputs if "reset" in n or "rst" in n}
    vectors.update({n: 0 for n in nl.inputs if n.startswith("scan_")})
    state, prev = {}, None
    result = np.empty((cycles, count))
    for step in range(cycles + 1):
        # Take the first sample with reset asserted and release it before counting activity.
        data = {n: (vectors[n] ^ (mask if step else 0)) if n in vectors and not n.startswith("scan_") else
                vectors[n] if n in vectors else rng.getrandbits(32) for n in sim.inputs}
        if clock in data:
            data[clock] = 0
        _, state, values = sim.simulate(lib_view, data, state, 32)
        if prev is not None:
            activity = {n: (v ^ prev.get(n, 0)).bit_count() / 32 for n, v in values.items()}
            clock_rates = {clock: 2.0} if clock else {}
            for net, c in gates.items():
                role = lib.cells[c.type].clock_gate or lib.cells[c.type].scan_clock_gate
                enable = nl.resolve(c.pins[role[1]])
                clock_rates[net] = 2.0 * values.get(enable, 0).bit_count() / 32
            queue = deque(clock_rates)
            while queue:
                source = queue.popleft()
                for target, _ in clock_buffers.get(source, ()):
                    if target not in clock_rates:
                        clock_rates[target] = clock_rates[source]
                        queue.append(target)
            activity.update(clock_rates)
            rate = np.fromiter((activity.get(net, 0.0) for net in pin_nets), dtype=float, count=len(pin_nets))
            result[step - 1] = leakage + np.bincount(pin_tiles, weights * rate, minlength=count)
        prev = values
    return result


def signoff(nl, lib, cons, def_path, *, parasitics=None, grid=12, config=None, output=None):
    if not def_path or not math.isfinite(cons.period) or cons.period <= 0 or not math.isfinite(lib.voltage) or lib.voltage <= 0:
        raise ValueError("multiphysics signoff requires a placed DEF, positive voltage and positive cycle period")
    if type(grid) is not int or not 2 <= grid <= 64:
        raise ValueError("physics grid must have 2 to 64 tiles per side")
    package, layers = _package(config)
    placement = read_def(def_path, include_placed=True)
    x0, y0, x1, y1 = placement.die
    dx, dy = (x1 - x0) / grid, (y1 - y0) / grid
    cell_set = {c.name for c in nl.cells}
    if layers.keys() - cell_set:
        raise ValueError("instance_layers contains unknown netlist instances")
    missing = sorted(cell_set - placement.fixed.keys())
    if missing or not cell_set:
        raise ValueError(f"DEF must place every timed instance ({len(missing)} missing, examples: {missing[:5]})")
    nz = 1 + max(layers.values(), default=0)
    n = grid * grid * nz
    if n > 32768:
        raise ValueError("physics grid exceeds 32,768 tiles across tiers")
    tile = {}
    for name in cell_set:
        x, y = placement.fixed[name]
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            raise ValueError(f"placed instance {name} lies outside the DEF die")
        tile[name] = (layers.get(name, 0) * grid + min(grid - 1, int((y - y0) / dy))) * grid + min(grid - 1, int((x - x0) / dx))
    power = _power_samples(nl, lib, cons, tile, n, parasitics)
    avg = power.mean(axis=0)
    current = power / lib.voltage
    static = avg / lib.voltage
    cap_dt = package.tile_decap_pf * 1e-3 / cons.period
    g_e = np.array([dy / (dx * package.sheet_ohms), dx / (dy * package.sheet_ohms),
                    1 / package.tier_ohms, 1 / package.bump_ohms])
    silicon = package.silicon_w_mk * package.thickness_um * 1e-6
    g_t = np.array([silicon * dy / dx, silicon * dx / dy,
                    package.silicon_w_mk * dx * dy * 1e-6 / package.thickness_um,
                    package.interface_w_m2k * dx * dy * 1e-12])
    dc, peak, rise = np.empty(n), np.empty(n), np.empty(n)
    vp = C.c_void_p
    solve = _binding("evo_multiphysics", [C.c_int] * 4 + [vp, vp, C.c_double] + [vp] * 6)
    if solve(grid, grid, nz, len(power), _p(g_e), _p(g_t), cap_dt, _p(static), _p(current), _p(avg), _p(dc), _p(peak), _p(rise)):
        raise ValueError("native electro-thermal mesh failed to converge")
    if np.max(peak) >= lib.voltage:
        raise ValueError("grid voltage collapsed under the requested workload")
    derate = np.power(1.0 / (1.0 - np.maximum(peak, 0) / lib.voltage), package.voltage_delay_exponent)
    derate *= 1 + package.thermal_delay_per_k * np.maximum(rise, 0)
    nominal = analyze_native(nl, lib, cons, parasitics=parasitics, batch_wire=True)
    f = FlatSta(nl, lib, cons, parasitics=parasitics, batch_wire=True)
    comb = np.array([derate[tile[c.name]] for c in f.comb])
    flops = np.array([derate[tile[c.name]] for c in nl.cells if lib.cells[c.type].is_ff])
    timing = np.empty(4)
    run = _binding("evo_sta_physics", [vp, vp] + [C.c_double] * 4 + [vp] * 3)
    if run(f.tl.h, f.h, cons.period, cons.uncertainty, cons.input_transition, f.wire_cap, _p(comb), _p(flops), _p(timing)):
        raise ValueError("unable to complete physics-aware native STA")
    summary = {"grid": [grid, grid, nz], "placed_instances": len(tile), "power_mW": float(avg.sum() * 1000),
               "ambient_C": package.ambient_c,
               "max_static_ir_drop_mV": float(dc.max() * 1000), "max_dynamic_ir_drop_mV": float(peak.max() * 1000),
               "junction_peak_C": float(rise.max() + package.ambient_c), "nominal_wns_ns": nominal.wns,
               "thermal_ir_wns_ns": float(timing[0]), "thermal_ir_min_period_ns": float(timing[2]),
               "max_cell_delay_multiplier": float(derate.max()), "modeled_cycles": len(power)}
    if output:
        output = Path(output).with_suffix(".physics.json")
        payload = {**summary, "die_um": placement.die,
                   "static_drop_mV": (1000 * dc).reshape(nz, grid, grid).tolist(),
                   "transient_max_drop_mV": (1000 * peak).reshape(nz, grid, grid).tolist(),
                   "junction_C": (package.ambient_c + rise).reshape(nz, grid, grid).tolist()}
        output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        summary["maps"] = str(output)
    return summary
