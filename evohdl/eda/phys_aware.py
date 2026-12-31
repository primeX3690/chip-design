"""Physical inputs for the flat synthesis and timing flow."""
from __future__ import annotations

import ctypes as C
import os
from dataclasses import dataclass, field

from evohdl.eda import native


@dataclass
class Floorplan:
    die: tuple[float, float, float, float] = ()
    fixed: dict[str, tuple[float, float]] = field(default_factory=dict)
    pins: dict[str, tuple[float, float]] = field(default_factory=dict)


def _reader(symbol, signature):
    lib = native.load()
    read = getattr(lib, symbol, None) if lib else None
    if read is None:
        raise native.Unsupported("build the native kernel for DEF and SPEF support")
    read.argtypes, read.restype = [C.c_char_p, signature], C.c_int
    return read


def read_def(path, *, include_placed=False):
    result = Floorplan()
    signature = C.CFUNCTYPE(None, C.c_int, C.c_char_p, *([C.c_double]*4))

    @signature
    def record(kind, name, x, y, x1, y1):
        if kind == 0:
            result.die = (x, y, x1, y1)
        else:
            table = result.fixed if kind == 1 else result.pins
            table[os.fsdecode(name)] = (x, y)

    if _reader("evo_read_def_placed" if include_placed else "evo_read_def", signature)(os.fsencode(path), record):
        raise ValueError(f"could not read rectangular DEF floorplan {path}")
    return result


def read_spef(path):
    result = {}
    signature = C.CFUNCTYPE(None, C.c_char_p, C.c_double, C.c_double)

    @signature
    def record(name, cap, delay):
        result[os.fsdecode(name).replace("\\", "")] = (cap, delay)

    if _reader("evo_read_spef", signature)(os.fsencode(path), record):
        raise ValueError(f"could not read distributed-net SPEF {path}")
    return result


def estimate_wires(nl, lib, floorplan, cap_per_um=0.0002, resistance_per_um=0.05):
    """Estimate routed length from known pin and fixed-cell anchors only."""
    spans = {}
    tracks = {}

    def point(net, xy):
        net = nl.resolve(net)
        x, y = xy
        if net not in spans:
            spans[net] = (x, y, x, y)
        else:
            lo_x, lo_y, hi_x, hi_y = spans[net]
            spans[net] = min(x, lo_x), min(y, lo_y), max(x, hi_x), max(y, hi_y)

    for port in nl.inputs + nl.outputs:
        if port in floorplan.pins:
            point(port, floorplan.pins[port])
    for cell in nl.cells:
        if cell.name in floorplan.fixed:
            for pin in lib.cells[cell.type].input_pins + lib.cells[cell.type].output_pins:
                point(cell.pins[pin], floorplan.fixed[cell.name])
    x0, y0, x1, y1 = floorplan.die
    bins = 8
    tile_width, tile_height = (x1-x0)/bins, (y1-y0)/bins
    demand = [[0.0]*(bins+1) for _ in range(bins+1)]

    def tile(value, origin, step):
        return max(0, min(bins-1, int((value-origin)/step)))

    for net, (left, bottom, right, top) in spans.items():
        length = right-left+top-bottom
        if length <= 0:
            continue
        tracks[net] = length
        lo_x, hi_x = tile(left, x0, tile_width), tile(right, x0, tile_width)+1
        lo_y, hi_y = tile(bottom, y0, tile_height), tile(top, y0, tile_height)+1
        share = length/((hi_x-lo_x)*(hi_y-lo_y))
        demand[lo_y][lo_x] += share
        demand[hi_y][hi_x] += share
        demand[lo_y][hi_x] -= share
        demand[hi_y][lo_x] -= share
    peak = 0.0
    for y in range(bins):
        row_sum = 0.0
        for x in range(bins):
            row_sum += demand[y][x]
            demand[y][x] = row_sum + (demand[y-1][x] if y else 0.0)
            peak = max(peak, demand[y][x])
    parasitics = {net: (length*cap_per_um, 0.5*length**2*cap_per_um*resistance_per_um*1e-3)
                  for net, length in tracks.items()}
    total = sum(tracks.values())
    return parasitics, {"anchored_nets": len(tracks), "hpwl_um": total,
                        "wire_demand_um_per_um2": total/((x1-x0)*(y1-y0)),
                        "peak_tile_wire_demand_um_per_um2": peak/(tile_width*tile_height),
                        "fixed_components": len(floorplan.fixed), "placed_pins": len(floorplan.pins)}


def timing_inputs(nl, lib, floorplan_path=None, spef_path=None, names=None):
    parasitics, summary = {}, {}
    if floorplan_path:
        parasitics, summary = estimate_wires(nl, lib, read_def(floorplan_path))
    if spef_path:
        known = {nl.resolve(p) for p in nl.inputs + nl.outputs}
        known.update(nl.resolve(net) for cell in nl.cells for net in cell.pins.values())
        raw = {emitted: internal for internal, emitted in (names or {}).items()}
        parsed = read_spef(spef_path)
        matched = {}
        for name, value in parsed.items():
            name = nl.resolve(raw.get(name, name))
            if name in known:
                matched[name] = value
        if not matched:
            raise ValueError("no SPEF nets match the timing netlist")
        parasitics.update(matched)
        summary.update(spef_nets=len(parsed), annotated_spef_nets=len(matched))
    return parasitics, summary


def read_timing_netlist(path, top, lib):
    from pathlib import Path
    from evohdl.eda.netlist import CONST0, CONST1
    from evohdl.eda.netlist_read import read_verilog_netlist

    nl = read_verilog_netlist(Path(path).read_text(encoding="utf-8"), lib, top)
    active = []
    for c in nl.cells:
        model = lib.cells[c.type]
        if not model.output_pins:
            continue
        if not model.input_pins and all(model.pins[p].expr and model.pins[p].expr[0] == "const" for p in model.output_pins):
            for p in model.output_pins:
                nl.aliases[c.pins[p]] = CONST1 if model.pins[p].expr[1] else CONST0
        else:
            active.append(c)
    nl.cells = active
    return nl
