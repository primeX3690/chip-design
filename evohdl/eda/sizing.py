"""
sizing.py -- timing-driven gate sizing on a mapped netlist (the `upsize` step of an ABC/commercial flow).

Cells of one function come in several drive strengths (…_1, _2, _4). Starting from the mapper's choice, repeatedly take
the critical path, try swapping each of its cells for a stronger sibling, keep the single swap with the best
min-period gain per area added, and stop when nothing improves. Functionally a no-op (same logic function), so the flow's
equivalence check still applies to the result. Uses the same STA the reports use.
"""
from __future__ import annotations

from typing import Dict, List, Tuple

from evohdl.eda.liberty import Library
from evohdl.eda.netlist import Netlist
from evohdl.eda.sta import Constraints, analyze


def drive_families(lib: Library) -> Dict[tuple, List[str]]:
    fam: Dict[tuple, List[str]] = {}
    for c in lib.combinational_cells():
        if len(c.output_pins) != 1:
            continue
        fam.setdefault((tuple(c.input_pins), tuple(c.output_pins), c.truth_table()), []).append(c.name)
    for k in fam:
        fam[k].sort(key=lambda n: (lib.cells[n].area, n))
    return fam


def size_for_timing_py(nl: Netlist, lib: Library, cons: Constraints, max_iter: int = 60, min_gain: float = 1e-4,
                    top_k: int = 6, target: float = None) -> dict:
    fam = drive_families(lib)
    kof = {n: k for k, names in fam.items() for n in names}
    byname = {c.name: c for c in nl.cells}
    rep = analyze(nl, lib, cons)
    start = rep.min_period
    swaps = 0
    for _ in range(max_iter):
        cur = rep.min_period
        if target is not None and cur <= target:
            break                              # timing budget met: do not spend more area
        best: Tuple[float, str, str] = (0.0, "", "")
        # pruning: only the top_k path cells with the largest stage delay, and only the next-larger drives of each
        steps, stage = rep.critical_path, {}
        for prev, st in zip(steps, steps[1:]):
            stage[st.inst] = max(stage.get(st.inst, 0.0), st.arrival - prev.arrival)     # v9 fix: key by INSTANCE (was the cell type -> no swap was ever found)
        for inst in sorted(stage, key=stage.get, reverse=True)[:top_k]:
            c = byname.get(inst)
            if c is None or c.type not in kof:
                continue
            old = c.type
            bigger = [n for n in fam[kof[old]] if lib.cells[n].area > lib.cells[old].area]
            for sib in bigger[:2]:
                c.type = sib
                gain = cur - analyze(nl, lib, cons).min_period
                c.type = old
                score = gain / max(lib.cells[sib].area - lib.cells[old].area, 1e-6)
                if gain > min_gain and score > best[0]:
                    best = (score, inst, sib)
        if not best[1]:
            break
        byname[best[1]].type = best[2]
        swaps += 1
        rep = analyze(nl, lib, cons)
    return {"swaps": swaps, "min_period_before": start, "min_period_after": rep.min_period}


def size_for_timing(nl: Netlist, lib: Library, cons: Constraints, max_iter: int = 60, min_gain: float = 1e-4,
                    top_k: int = 6, target: float = None) -> dict:
    """Timing-driven sizing. Default: C++ Lagrangian-relaxation sizer (native/sta.hpp). EVOHDL_SIZER=python|greedy|lr overrides;
    anything the kernel cannot model (liberty wire-load, parasitics, odd cells) falls back to the Python reference."""
    import os
    mode = os.environ.get("EVOHDL_SIZER", "lr")
    if mode != "python":
        try:
            from evohdl.eda import native, native_sta
            if native.available():
                info = native_sta.size_native(nl, lib, cons, target=target, mode="greedy" if mode == "greedy" else "lr")
                return info
        except Exception as e:                      # Unsupported / library problems -> reference implementation
            if type(e).__name__ not in ("Unsupported", "AttributeError", "KeyError"):
                raise
    return size_for_timing_py(nl, lib, cons, max_iter, min_gain, top_k, target)
