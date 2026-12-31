"""
native_sta.py -- ctypes glue for the C++ STA and gate sizer (native/sta.hpp).

    analyze_native(nl, lib, cons)             -> StaLite(wns, tns, min_period, n_endpoints)   (parity-tested against sta.analyze)
    size_native(nl, lib, cons, target=None)   -> info dict   (Lagrangian-relaxation sizing; mutates nl.cells[*].type)

Supported: the flat / no wire-load model with single-output combinational cells of <= 6 inputs plus DFFs (D, Q, CLK).
Anything else (liberty wire-load model, extracted parasitics, multi-output cells) raises native.Unsupported and the caller falls
back to the Python reference (sta.analyze / sizing.size_for_timing_py).
"""
from __future__ import annotations

import ctypes
import hashlib
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np

from evohdl.eda import native
from evohdl.eda.liberty import Library
from evohdl.eda.netlist import CONST0, CONST1, Netlist
from evohdl.eda.sta import Constraints, _arcs_for

_SENSE = {"positive_unate": 0, "negative_unate": 1}
_TLIBS: Dict[tuple, "TLibHandle"] = {}


@dataclass
class StaLite:
    wns: float
    tns: float
    min_period: float
    endpoints: int
    ep_slack: Optional[np.ndarray] = None


def _p(a):
    return a.ctypes.data_as(ctypes.c_void_p) if a.size else None


class TLibHandle:
    def __init__(self, lib: Library):
        from evohdl.eda.sizing import drive_families
        self.cell_names: List[str] = list(lib.cells)
        self.cidx = {n: i for i, n in enumerate(self.cell_names)}
        tabs: List = []
        tid: Dict[int, int] = {}

        def T(table) -> int:
            k = id(table)
            if k not in tid:
                tid[k] = len(tabs)
                tabs.append(table)
            return tid[k]

        n = len(self.cell_names)
        area = np.zeros(n); leak = np.zeros(n); ff = np.zeros(n, np.int8); nin = np.zeros(n, np.int32); cap = np.zeros((n, 6))
        a_ok = np.zeros((n, 6), np.int8); a_sense = np.full((n, 6), 2, np.int8); a_tab = np.full((n, 6, 4), -1, np.int32)
        q_ok = np.zeros(n, np.int8); q_sense = np.full(n, 2, np.int8); q_tab = np.full((n, 4), -1, np.int32)
        su = np.full((n, 2), -1, np.int32); hold = np.full_like(su, -1); fam_id = np.full(n, -1, np.int32)
        self.unsupported: Dict[str, str] = {}
        keys = ("cell_rise", "cell_fall", "rise_transition", "fall_transition")
        for i, name in enumerate(self.cell_names):
            lc = lib.cells[name]
            area[i], leak[i] = lc.area, lc.leakage
            if lc.is_ff:
                ff[i] = 1
                if "D" not in lc.pins or "Q" not in lc.pins:
                    self.unsupported[name] = "flop without D/Q pins"
                    continue
                cap[i, 0] = lc.pins["D"].capacitance
                arc = _arcs_for(lc, "Q", "CLK")
                if arc is not None:
                    q_ok[i] = 1
                    for k, kn in enumerate(keys):
                        if kn in arc.tables:
                            q_tab[i, k] = T(arc.tables[kn])
                sa = next((a for a in lc.pins["D"].arcs if a.timing_type.startswith("setup")), None)
                ha = next((a for a in lc.pins["D"].arcs if a.timing_type == "hold_rising" and a.related_pin == "CLK"), None)
                for constraint, indices in ((sa, su), (ha, hold)):
                    if constraint:
                        for e, kn in enumerate(("rise_constraint", "fall_constraint")):
                            if kn in constraint.tables:
                                indices[i, e] = T(constraint.tables[kn])
                continue
            ins, outs = lc.input_pins, lc.output_pins
            if len(outs) != 1 or len(ins) > 6:
                self.unsupported[name] = f"{len(ins)} inputs / {len(outs)} outputs"
                continue
            nin[i] = len(ins)
            for p, ip in enumerate(ins):
                cap[i, p] = lc.pins[ip].capacitance
                arc = _arcs_for(lc, outs[0], ip)
                if arc is None:
                    continue
                a_ok[i, p] = 1
                a_sense[i, p] = _SENSE.get(arc.sense, 2)
                for k, kn in enumerate(keys):
                    if kn in arc.tables:
                        a_tab[i, p, k] = T(arc.tables[kn])
        fams = drive_families(lib)
        fstart, fmem = [0], []
        for fi, (_, names) in enumerate(sorted(fams.items(), key=lambda kv: kv[1][0])):     # deterministic family ids: by first member name
            for nm in names:
                fam_id[self.cidx[nm]] = fi
                fmem.append(self.cidx[nm])
            fstart.append(len(fmem))
        tn1 = np.asarray([len(t.idx1) for t in tabs], np.int32); tn2 = np.asarray([len(t.idx2) for t in tabs], np.int32)
        x1 = np.concatenate([np.asarray(t.idx1, float) for t in tabs]) if tabs else np.zeros(0)
        x2 = np.concatenate([np.asarray(t.idx2, float) for t in tabs]) if tabs else np.zeros(0)
        vv = np.concatenate([np.asarray(t.values, float).reshape(-1) for t in tabs]) if tabs else np.zeros(0)
        self._keep = (area, leak, ff, nin, cap, a_ok, a_sense, a_tab, q_ok, q_sense, q_tab, su, fam_id, tn1, tn2, x1, x2, vv,
                      np.asarray(fstart, np.int32), np.asarray(fmem, np.int32))
        self.area = area
        L = native.load()
        self.h = L.evo_tlib_new(len(tabs), _p(tn1), _p(tn2), _p(x1), _p(x2), _p(vv), n, _p(area), _p(leak), _p(ff), _p(nin), _p(cap),
                                _p(a_ok), _p(a_sense), _p(a_tab), _p(q_ok), _p(q_sense), _p(q_tab), _p(su), _p(fam_id), len(fstart) - 1,
                                _p(self._keep[-2]), _p(self._keep[-1]))
        setter = getattr(L, "evo_area_library", None)
        if setter is not None and self.cell_names:
            from evohdl.eda.area_recovery import _library_limits
            holds, caps, slews = _library_limits(lib, self.cell_names)
            setter.argtypes = [ctypes.c_void_p] * 4
            setter.restype = None
            setter(self.h, _p(holds), _p(caps), _p(slews))
        set_hold = getattr(L, "evo_area_hold_tables", None)
        if set_hold is not None and self.cell_names:
            set_hold.argtypes = [ctypes.c_void_p] * 2
            set_hold.restype = None
            set_hold(self.h, _p(hold))

    def __del__(self):
        try:
            if self.h:
                native.load().evo_tlib_free(self.h)
        except Exception:
            pass


def _tlib(lib: Library) -> TLibHandle:
    h = hashlib.blake2b(digest_size=16)
    h.update(repr((lib.default_max_capacitance, lib.default_max_transition)).encode())
    for n, c in lib.cells.items():          # the key must cover everything TLibHandle bakes in: areas, pin caps AND every timing table
        h.update(f"{n}|{c.area!r}|{c.leakage!r};".encode())
        for pn, pin in c.pins.items():
            h.update(repr((pn, pin.direction, pin.function, pin.capacitance, pin.max_capacitance, pin.max_transition)).encode())
            for arc in pin.arcs:
                h.update(repr((arc.related_pin, arc.sense, arc.timing_type)).encode())
                for kn, t in arc.tables.items():
                    h.update(kn.encode()); h.update(repr((t.idx1, t.idx2, t.values)).encode())
    key = (lib.name, h.hexdigest())
    t = _TLIBS.pop(key, None)
    if t is None:
        t = TLibHandle(lib)
        while len(_TLIBS) >= 4:
            _TLIBS.pop(next(iter(_TLIBS)))
    _TLIBS[key] = t
    return t


class FlatSta:
    """A netlist flattened for the C++ STA. `comb` lists the netlist cells in the order of the type vector."""

    def __init__(self, nl: Netlist, lib: Library, cons: Constraints, *, batch_wire=False, parasitics=None, cryo_wire=None,
                 keep_ids=False):
        model = getattr(cons, "wire_model", "flat")
        if parasitics is None and model not in ("flat", "none") and not (batch_wire and model == "liberty"):
            raise native.Unsupported(f"wire model {cons.wire_model!r} is only supported by the Python STA")
        self.tl = tl = _tlib(lib)
        ids = {CONST0: 0, CONST1: 1}

        def nid(n):
            i = ids.get(n)
            if i is None:
                i = ids[n] = len(ids)
            return i

        res = nl.resolve
        in_ids, in_delay = [], []
        for n in nl.inputs:
            if n == nl.clock or n == cons.clock_port:
                continue
            in_ids.append(nid(n)); in_delay.append(cons.input_delay.get(n, cons.default_input_delay))
        ty, inn, outn, comb = [], [], [], []
        fty, fq, fd = [], [], []
        for c in nl.cells:
            ci = tl.cidx[c.type]
            if c.type in tl.unsupported:
                raise native.Unsupported(f"cell {c.type}: {tl.unsupported[c.type]}")
            lc = lib.cells[c.type]
            if lc.is_ff:
                fty.append(ci); fq.append(nid(c.pins["Q"])); fd.append(nid(res(c.pins["D"])))
                continue
            row = [nid(res(c.pins[p])) for p in lc.input_pins]
            ty.append(ci); inn.extend(row + [0] * (6 - len(row))); outn.append(nid(c.pins[lc.output_pins[0]])); comb.append(c)
        out_ids, out_delay, out_load = [], [], []
        for o in nl.outputs:
            out_ids.append(nid(res(nl.aliases.get(o, o))))
            out_delay.append(cons.output_delay.get(o, cons.default_output_delay)); out_load.append(cons.load.get(o, cons.default_load))
        self.comb = comb
        if cryo_wire is not None or keep_ids:
            self.ids = ids
        self.type = np.asarray(ty, np.int32)
        self.nets = len(ids)
        A = lambda x, dt: np.asarray(x, dt)
        self._a = (self.type, A(inn, np.int32), A(outn, np.int32), A(fty, np.int32), A(fq, np.int32), A(fd, np.int32), A(in_ids, np.int32),
                   A(in_delay, float), A(out_ids, np.int32), A(out_delay, float), A(out_load, float))
        a = self._a
        self.h = native.load().evo_tnl_new(self.nets, len(ty), _p(a[0]), _p(a[1]), _p(a[2]), len(fty), _p(a[3]), _p(a[4]), _p(a[5]),
                                           len(in_ids), _p(a[6]), _p(a[7]), len(out_ids), _p(a[8]), _p(a[9]), _p(a[10]))
        self.cons = cons
        self.wire_cap = 0.0015 if model == "flat" else 0.0
        if parasitics is not None:
            caps, wire_delay = np.zeros(self.nets), np.zeros(self.nets)
            for net, (cap, delay) in parasitics.items():
                if (i := ids.get(res(net))) is not None:
                    caps[i], wire_delay[i] = cap, delay
            setter = getattr(native.load(), "evo_sta_parasitics", None)
            if setter is None:
                raise native.Unsupported("native kernel predates SPEF timing support")
            setter.argtypes = [ctypes.c_void_p]*3
            setter.restype = None
            setter(self.h, _p(caps), _p(wire_delay))
            self.wire_cap = 0.0
        elif batch_wire and model == "liberty":
            from collections import Counter
            wire = lib.wire_loads.get(cons.wire_load_name or lib.default_wire_load or "")
            if wire:
                lengths = wire["fanout_length"]
                top = max(lengths)
                fanouts = Counter(res(c.pins[p]) for c in nl.cells for p in lib.cells[c.type].input_pins)
                caps = np.zeros(self.nets)
                for net, count in fanouts.items():
                    if net in ids:
                        length = lengths.get(count, lengths[top] + (count-top)*wire["slope"])
                        caps[ids[net]] = length*wire["cap"]
                set_caps = getattr(native.load(), "evo_batch_wire_cap", None)
                if set_caps is None:
                    raise native.Unsupported("native kernel predates Batch A wire-load support")
                set_caps.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
                set_caps.restype = None
                set_caps(self.h, _p(caps))
        if cryo_wire is not None:
            setter = getattr(native.load(), "evo_sta_cryo_wire", None)
            if setter is None:
                raise native.Unsupported("rebuild the native kernel for Cryo-CMOS STA")
            setter.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.c_double]
            setter.restype = None
            setter(self.h, *cryo_wire)
            self.wire_cap *= cryo_wire[0]
            if any(c.attributes for c in comb):
                protect = np.asarray([bool(c.attributes) for c in comb], np.uint8)
                setter = native.load().evo_sta_cryo_protect
                setter.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
                setter.restype = None
                setter(self.h, _p(protect))

    def __del__(self):
        try:
            if self.h:
                native.load().evo_tnl_free(self.h)
        except Exception:
            pass


def analyze_native(nl: Netlist, lib: Library, cons: Optional[Constraints] = None, want_slacks: bool = False, *,
                   parasitics=None, batch_wire=False, cryo_wire=None) -> StaLite:
    cons = cons or Constraints()
    f = FlatSta(nl, lib, cons, parasitics=parasitics, batch_wire=batch_wire, cryo_wire=cryo_wire)
    res = np.zeros(5)
    ep = np.zeros(len(nl.outputs) + sum(1 for c in nl.cells if lib.cells[c.type].is_ff) + 1) if want_slacks else None
    rc = native.load().evo_sta(f.tl.h, f.h, _p(f.type), cons.period, cons.uncertainty, cons.input_transition, f.wire_cap, _p(res),
                               _p(ep) if ep is not None else None)
    if rc:
        raise ValueError("combinational loop in the netlist")
    return StaLite(float(res[0]), float(res[1]), float(res[2]), int(res[3]), ep[:int(res[3])] if ep is not None else None)


def size_native(nl: Netlist, lib: Library, cons: Constraints, target: Optional[float] = None, iters: int = 30,
                area_per_delay: float = 5.0, mode: str = "lr", polish: bool = True) -> dict:
    """Gate sizing in C++. `target` (ns period): meet it with the least area; None: minimise the period while each 1% of period costs at
    most `area_per_delay` % of area. mode='lr' (Lagrangian relaxation, default) or 'greedy' (exact-trial greedy)."""
    f = FlatSta(nl, lib, cons)
    types = f.type.copy()
    info = np.zeros(9)
    rc = native.load().evo_size(f.tl.h, f.h, _p(types), cons.period, cons.uncertainty, cons.input_transition, f.wire_cap,
                                float(target) if target else 0.0, iters, area_per_delay, 1 if mode == "greedy" else 0, 1 if polish else 0, _p(info))
    if rc:
        raise ValueError("combinational loop in the netlist")
    for c, t in zip(f.comb, types.tolist()):
        c.type = f.tl.cell_names[t]
    return {"swaps": int(info[5]), "min_period_before": float(info[0]), "min_period_after": float(info[1]),
            "area_before": float(info[2]), "area_after": float(info[3]), "wns_after": float(info[4]), "iterations": int(info[6]),
            "sta_runs": int(info[7]), "target_met": bool(info[8]), "method": f"native-{mode}"}
