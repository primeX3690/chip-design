"""
pareto.py -- (area, delay) Pareto frontier of technology mapping.

The C++ mapper (native/map.hpp) maps for minimum nominal delay and then runs exact-area recovery against a *required time*. Relaxing
that required time from D_min to D_min * (1 + slack) (or to an absolute target) lets the recovery trade delay for area; sweeping the
slack walks the frontier. Every point is a complete, verified-by-construction cover; the `sta_period` column is the real NLDM
min-period from the C++ STA, `nominal` is the mapper's own delay model.

    pts = pareto_sweep(aig, lib, slacks=(0, .05, .1, .2, .4))
    best = pick_for_target(pts, target_period_ns)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Sequence

from evohdl.eda.aig import Aig
from evohdl.eda.liberty import Library
from evohdl.eda.sta import Constraints, analyze
from evohdl.eda.techmap import TechMapper


@dataclass
class ParetoPoint:
    slack: float
    area: float
    cells: int
    nominal_dmin: float
    nominal_dreq: float
    sta_period: float
    netlist: object = None
    dominated: bool = False


def pareto_sweep(aig: Aig, lib: Library, slacks: Sequence[float] = (0.0, 0.05, 0.1, 0.2, 0.4, 0.8), name: str = "top",
                 keep_netlists: bool = True, pareto_k: int = 6) -> List[ParetoPoint]:
    from evohdl.eda import native
    if not native.available():
        raise RuntimeError("pareto_sweep needs the C++ kernel")
    pts: List[ParetoPoint] = []
    for s in slacks:
        tm = TechMapper(lib, "delay")
        tm.delay_slack = float(s)
        tm.pareto_k = pareto_k
        nl = tm.map(aig, name)
        cons = Constraints(period=10.0, clock_port=nl.clock)
        try:
            from evohdl.eda.native_sta import analyze_native
            per = analyze_native(nl, lib, cons).min_period
        except Exception:
            per = analyze(nl, lib, cons).min_period
        d0, d1 = getattr(tm, "last_delays", (0.0, 0.0))
        pts.append(ParetoPoint(float(s), nl.area(lib), len(nl.cells), d0, d1, per, nl if keep_netlists else None))
    for p in pts:                                   # mark dominated points (another point is no worse in both and better in one)
        p.dominated = any(q is not p and q.area <= p.area and q.sta_period <= p.sta_period and (q.area < p.area or q.sta_period < p.sta_period) for q in pts)
    return pts


def pick_for_target(points: List[ParetoPoint], target_period: float):
    ok = [p for p in points if p.sta_period <= target_period]
    return min(ok, key=lambda p: (p.area, p.sta_period)) if ok else min(points, key=lambda p: p.sta_period)


def frontier(points: List[ParetoPoint]) -> List[ParetoPoint]:
    """The non-dominated points in (STA period, area), sorted by period: period strictly increases and area strictly decreases along it.
    (Single heuristic runs need not be monotone in the nominal-delay slack; the frontier of all runs is.)"""
    pts = sorted(points, key=lambda p: (p.sta_period, p.area))
    out: List[ParetoPoint] = []
    best_area = float("inf")
    for p in pts:
        if p.area < best_area - 1e-9:
            out.append(p); best_area = p.area
    return out
