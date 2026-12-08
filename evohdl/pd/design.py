"""design.py -- physical view of a Netlist: movable instances, fixed IO pads, nets (pin lists)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from evohdl.eda.liberty import Library
from evohdl.eda.netlist import CONST0, CONST1, Netlist
from evohdl.pd.tech import Tech


@dataclass
class PDesign:
    name: str
    cell_names: List[str]
    cell_types: List[str]
    widths: List[int]                      # sites
    nets: Dict[str, List[Tuple[str, int]]] # net -> [("c", idx) | ("p", port_idx)]
    port_names: List[str]
    port_dir: List[str]
    core_w: int = 0                        # sites
    core_rows: int = 0
    x: List[float] = field(default_factory=list)   # lower-left x of each cell (sites)
    y: List[int] = field(default_factory=list)     # row index
    port_xy: List[Tuple[float, float]] = field(default_factory=list)
    tech: Tech = field(default_factory=Tech)
    netpins: Dict[str, List[Tuple[str, str]]] = field(default_factory=dict)   # net -> [(instance|"PIN", pin)]
    ysc: int = 6                           # row height in sites (physical y = (row + 0.5) * ysc)

    @property
    def ncells(self) -> int:
        return len(self.cell_names)

    def pin_xy(self, ref: Tuple[str, int]) -> Tuple[float, float]:
        kind, i = ref
        if kind == "p":
            return self.port_xy[i]
        return (self.x[i] + self.widths[i] / 2.0, (self.y[i] + 0.5) * self.ysc)

    def hpwl(self) -> float:
        tot = 0.0
        for pins in self.nets.values():
            if len(pins) < 2:
                continue
            xs, ys = zip(*(self.pin_xy(p) for p in pins))
            tot += (max(xs) - min(xs)) + (max(ys) - min(ys))
        return tot

    @property
    def core_h(self) -> int:
        return self.core_rows * self.ysc

    def um(self, sites: float) -> float:
        return sites * self.tech.site_um


def build(nl: Netlist, lib: Library, tech: Tech) -> PDesign:
    ports = [(n, "in") for n in nl.inputs if n != nl.clock] + [(o, "out") for o in nl.outputs]
    port_idx = {n: i for i, (n, _) in enumerate(ports)}
    ysc = max(1, int(round(tech.row_um / tech.site_um)))
    widths = [max(1, int(math.ceil(lib.cells[c.type].area * tech.area_unit_um2 / (tech.row_um * tech.site_um))))
              for c in nl.cells]
    nets: Dict[str, List[Tuple[str, int]]] = {}
    netpins: Dict[str, List[Tuple[str, str]]] = {}
    for ci, c in enumerate(nl.cells):
        lc = lib.cells[c.type]
        for p in lc.pins:
            if p == "CLK" or p not in c.pins:
                continue                   # ideal clock network: not placed/routed here
            net = nl.resolve(c.pins[p]) if lc.pins[p].direction == "input" else c.pins[p]
            if net in (CONST0, CONST1):
                continue
            nets.setdefault(net, []).append(("c", ci))
            netpins.setdefault(net, []).append((c.name, p))
    for n, d in ports:
        if d == "in":
            nets.setdefault(n, []).append(("p", port_idx[n]))
            netpins.setdefault(n, []).append(("PIN", n))
    for o in nl.outputs:
        net = nl.resolve(nl.aliases.get(o, o))
        if net in (CONST0, CONST1):
            continue
        nets.setdefault(net, []).append(("p", port_idx[o]))
        netpins.setdefault(net, []).append(("PIN", o))
    # dedupe pins (a cell may use one net on several pins)
    for k, v in nets.items():
        nets[k] = list(dict.fromkeys(v))
    nets = {k: v for k, v in nets.items() if len(v) >= 2}
    netpins = {k: netpins[k] for k in nets}
    d = PDesign(nl.name, [c.name for c in nl.cells], [c.type for c in nl.cells], widths, nets,
                [n for n, _ in ports], [t for _, t in ports], tech=tech, netpins=netpins, ysc=ysc)
    total = sum(widths)
    cap_sites = total / max(0.05, tech.utilization)                  # row length needed over all rows
    d.core_rows = max(2, int(round(math.sqrt(cap_sites / ysc * max(0.1, tech.aspect)))))
    d.core_w = max(max(widths, default=1) + 1, int(math.ceil(cap_sites / d.core_rows)))
    # IO pads: inputs on the left edge, outputs on the right edge, evenly spread
    ins = [i for i, (_, t) in enumerate(ports) if t == "in"]
    outs = [i for i, (_, t) in enumerate(ports) if t == "out"]
    d.port_xy = [(0.0, 0.0)] * len(ports)
    for lst, xx in ((ins, 0.0), (outs, float(d.core_w))):
        for k, i in enumerate(lst):
            d.port_xy[i] = (xx, (k + 0.5) * d.core_h / max(1, len(lst)))
    d.x = [d.core_w / 2.0] * d.ncells
    d.y = [d.core_rows // 2] * d.ncells
    return d
