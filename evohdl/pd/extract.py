"""extract.py -- lumped parasitic extraction from routed length: per-net wire capacitance and Elmore delay.

net C = c_per_um * L ; net R = r_per_um * L + via_ohm * vias ; Elmore (lumped, pessimistic for multi-sink nets):
delay = R * (C/2 + sum(sink pin caps)).  ohm * pF = ps."""
from __future__ import annotations

from typing import Dict, Tuple

from evohdl.eda.liberty import Library
from evohdl.eda.netlist import Netlist
from evohdl.pd.design import PDesign
from evohdl.pd.route import RouteResult


def extract(d: PDesign, rt: RouteResult, nl: Netlist, lib: Library) -> Dict[str, Tuple[float, float]]:
    t = d.tech
    sink_cap: Dict[str, float] = {}
    for c in nl.cells:
        lc = lib.cells[c.type]
        for p in lc.input_pins:
            if p == "CLK":
                continue
            net = nl.resolve(c.pins[p])
            sink_cap[net] = sink_cap.get(net, 0.0) + lc.pins[p].capacitance
    out: Dict[str, Tuple[float, float]] = {}
    for net, refs in d.nets.items():
        L, V = rt.net_len_vias(net)
        xs, ys = zip(*(d.pin_xy(r) for r in refs))
        hp_um = (max(xs) - min(xs)) * t.site_um + (max(ys) - min(ys)) * t.site_um
        # routed length counts gcell steps (g sites each); never report less than the pin bounding box
        len_um = max(L * rt.g * t.site_um, hp_um)
        C = t.c_pf_per_um * len_um
        R = t.r_ohm_per_um * len_um + t.via_ohm * V
        delay_ns = R * (C / 2.0 + sink_cap.get(net, 0.0)) / 1000.0
        out[net] = (C, delay_ns)
    return out
