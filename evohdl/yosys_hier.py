"""
yosys_hier.py -- hierarchical synthesis from a multi-module Yosys JSON (`read_verilog; proc; memory; opt_clean; write_json out.json`, no flatten).

    from evohdl.yosys_hier import load_yosys_json, synthesize_hierarchy
    d   = load_yosys_json("design.json")                   # parse + module dependency DAG (bottom-up order) + module signatures
    res = synthesize_hierarchy(d, lib, top="top", jobs=4)   # flat AIG built by C++ template stamping -> partition = module instances ->
                                                            # unique blocks synthesised once -> stitched -> FORMAL cut-point LEC
    res["netlist"], res["certificate"], res["ilm"], res["modules"], res["dedup"]

No live Yosys is needed: the loader reads the JSON, so the whole pipeline (and its pytest fixture) works offline.

Cells understood (bit-blasted to the AIG): the Yosys internal gate cells `$_NOT_ $_AND_ $_OR_ $_XOR_ $_NAND_ $_NOR_ $_XNOR_ $_ANDNOT_ $_ORNOT_ $_MUX_
$_NMUX_ $_AOI3_ $_OAI3_ $_AOI4_ $_OAI4_` and the word-level cells `$not $and $or $xor $xnor $mux $reduce_and/or/xor/xnor/bool $logic_not/and/or
$eq $ne $lt $le $gt $ge $add $sub $neg $mul $shl $shr` (signed / unsigned, width-extended like Yosys). Instances of other modules in the same file are
hierarchy. Flops / latches / memories / $div / $mod / $pow / $pmux raise `Unsupported` with the cell name (run `synth -run :fine; techmap; opt` first
to reduce them to gates; sequential designs belong to evohdl.eda.flow, not the combinational scale flow).
`x`/`z` bits are read as constant 0 (reported in `warnings`).

Hierarchy handling
  * Module Dependency DAG: edges module -> instantiated modules, topological bottom-up order, cycles rejected.
  * Module signature = BLAKE2b over (ports, canonically numbered own cells, child signatures and their connection structure) + the Liberty content hash,
    so identical modules under different names share one signature and a different library invalidates it.
  * LEAF modules (no instances) become C++ templates stamped K times (`evo_aig_stamp`); non-leaf modules are bit-blasted cell by cell around their
    children. Each stamped leaf instance, and each contiguous run of own-logic nodes of a non-leaf instance, is one partition block (ids increase in
    creation order = topological order, so the quotient graph is acyclic). Identical blocks are synthesised ONCE by scale.run_scale_flow (dedup) and
    verified by the formal cut-point LEC (per block A_b == B_b over cut inputs; conjunction = global proof).
  * ILM (Interface Logic Model) per unique block / module: input pin capacitance, worst output arrival from all inputs at t = 0, structural
    input->output dependency counts, cell / area totals -- enough to time the module as a black box without its internals.
  * Certificate: JSON-able dict {design, top, library_hash, module_signatures, blocks:[{signature, instances, block_lec}], cutpoint_lec, ...}.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections import OrderedDict
from typing import Dict, List, Optional

import numpy as np

from evohdl.eda import native
from evohdl.eda.aig import Aig
from evohdl.eda.native import NativeAig


class Unsupported(Exception):
    pass


# ------------------------------------------------------------------------------------------------------------------------------ parsing
def _int(v, default=0) -> int:
    if v is None:
        return default
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        v = v.strip()
        if re.fullmatch(r"[01]+", v):
            return int(v, 2)
        try:
            return int(v)
        except ValueError:
            return default
    return default


class YModule:
    def __init__(self, name: str, d: dict):
        self.name = name
        self.ports = OrderedDict()                      # name -> (direction, [bits])
        for pn, p in d.get("ports", {}).items():
            self.ports[pn] = (p["direction"], list(p["bits"]))
        self.cells = OrderedDict(d.get("cells", {}))
        self.children: List[str] = []                   # instance names whose type is another module (filled by load)
        self.sig: Optional[str] = None

    def input_bits(self):
        return [b for pn, (dr, bits) in self.ports.items() if dr == "input" for b in bits]

    def output_bits(self):
        return [b for pn, (dr, bits) in self.ports.items() if dr == "output" for b in bits]


class YDesign:
    def __init__(self, modules: "OrderedDict[str, YModule]"):
        self.modules = modules
        self.order: List[str] = []                      # bottom-up
        self.warnings: List[str] = []


def load_yosys_json(src) -> YDesign:
    d = json.load(open(src)) if isinstance(src, (str, bytes)) or hasattr(src, "__fspath__") else src
    mods = OrderedDict((n, YModule(n, m)) for n, m in d["modules"].items())
    for m in mods.values():
        m.children = [cn for cn, c in m.cells.items() if c["type"] in mods]
    des = YDesign(mods)
    state: Dict[str, int] = {}

    def visit(n: str, path: List[str]):
        if state.get(n) == 2:
            return
        if state.get(n) == 1:
            raise ValueError("module instantiation cycle: " + " -> ".join(path + [n]))
        state[n] = 1
        for cn in sorted(mods[n].children):
            visit(mods[n].cells[cn]["type"], path + [n])
        state[n] = 2
        des.order.append(n)
    for n in mods:
        visit(n, [])
    return des


def dependency_dag(d: YDesign) -> Dict[str, List[str]]:
    return {n: sorted({m.cells[c]["type"] for c in m.children}) for n, m in d.modules.items()}


# ------------------------------------------------------------------------------------------------------------------------------ signatures
def lib_hash(lib) -> str:
    h = hashlib.blake2b(digest_size=10)
    h.update(lib.name.encode())
    for n, c in lib.cells.items():
        h.update(f"{n}|{c.area!r};".encode())
    return h.hexdigest()


def compute_signatures(d: YDesign, lib=None) -> Dict[str, str]:
    lh = lib_hash(lib) if lib is not None else ""
    for name in d.order:
        m = d.modules[name]
        canon: Dict[object, int] = {}

        def cid(b):
            if isinstance(b, str):
                return b
            if b not in canon:
                canon[b] = len(canon)
            return canon[b]
        h = hashlib.blake2b(digest_size=16)
        h.update(lh.encode())
        for pn, (dr, bits) in m.ports.items():                          # interface first: canonical ids follow port order
            h.update(f"P{pn}:{dr}:{[cid(b) for b in bits]};".encode())
        for cn in sorted(m.cells):
            c = m.cells[cn]
            t = c["type"]
            if t in d.modules:
                t = "#" + d.modules[t].sig
            par = sorted((k, str(v)) for k, v in c.get("parameters", {}).items())
            h.update(f"C{t}:{par}:{sorted((p, [cid(b) for b in bits]) for p, bits in c['connections'].items())};".encode())
        m.sig = h.hexdigest()
    return {n: d.modules[n].sig for n in d.order}


# ------------------------------------------------------------------------------------------------------------------------------ bit-blasting
class _Blaster:
    """Builds AIG logic in a native arena through the C API (one ctypes call per AND; cheap for module-sized logic)."""

    def __init__(self, h):
        self.h = h
        self.lib = native.load()

    def AND(self, a, b): return self.lib.evo_aig_and(self.h, a, b)
    def NOT(self, a): return a ^ 1
    def OR(self, a, b): return self.AND(a ^ 1, b ^ 1) ^ 1
    def XOR(self, a, b): return self.OR(self.AND(a, b ^ 1), self.AND(a ^ 1, b))
    def MUX(self, s, a, b): return self.OR(self.AND(s ^ 1, a), self.AND(s, b))
    def FA(self, a, b, c):
        t = self.XOR(a, b)
        return self.XOR(t, c), self.OR(self.AND(a, b), self.AND(t, c))


def _ext(bits: List[int], width: int, signed: bool) -> List[int]:
    bits = list(bits[:width])
    pad = bits[-1] if (signed and bits) else 0
    return bits + [pad] * (width - len(bits))


def _add(B: _Blaster, a: List[int], b: List[int], cin: int = 0):
    out, c = [], cin
    for x, y in zip(a, b):
        s, c = B.FA(x, y, c)
        out.append(s)
    return out, c


def _cell_outputs(B: _Blaster, t: str, c: dict, get) -> Dict[str, List[int]]:
    """Evaluate one internal cell; `get(port)` returns the literal list of an input port. Returns {output port: literals}."""
    par = c.get("parameters", {})
    yw = _int(par.get("Y_WIDTH"), 1)
    sa, sb = bool(_int(par.get("A_SIGNED"))), bool(_int(par.get("B_SIGNED")))
    if t.startswith("$_"):
        g = lambda p: get(p)[0]
        gate = {"$_NOT_": lambda: B.NOT(g("A")), "$_AND_": lambda: B.AND(g("A"), g("B")), "$_OR_": lambda: B.OR(g("A"), g("B")),
                "$_XOR_": lambda: B.XOR(g("A"), g("B")), "$_NAND_": lambda: B.AND(g("A"), g("B")) ^ 1, "$_NOR_": lambda: B.OR(g("A"), g("B")) ^ 1,
                "$_XNOR_": lambda: B.XOR(g("A"), g("B")) ^ 1, "$_ANDNOT_": lambda: B.AND(g("A"), g("B") ^ 1), "$_ORNOT_": lambda: B.OR(g("A"), g("B") ^ 1),
                "$_MUX_": lambda: B.MUX(g("S"), g("A"), g("B")), "$_NMUX_": lambda: B.MUX(g("S"), g("A"), g("B")) ^ 1,
                "$_AOI3_": lambda: B.OR(B.AND(g("A"), g("B")), g("C")) ^ 1, "$_OAI3_": lambda: B.AND(B.OR(g("A"), g("B")), g("C")) ^ 1,
                "$_AOI4_": lambda: B.OR(B.AND(g("A"), g("B")), B.AND(g("C"), g("D"))) ^ 1,
                "$_OAI4_": lambda: B.AND(B.OR(g("A"), g("B")), B.OR(g("C"), g("D"))) ^ 1}.get(t)
        if gate is None:
            raise Unsupported(f"cell type {t} (sequential / unsupported gate): reduce with `techmap; opt` or use evohdl.eda.flow for sequential designs")
        return {"Y": [gate()]}
    if t in ("$not",):
        return {"Y": [B.NOT(x) for x in _ext(get("A"), yw, sa)]}
    if t in ("$and", "$or", "$xor", "$xnor"):
        a, b = _ext(get("A"), yw, sa), _ext(get("B"), yw, sb)
        f = {"$and": B.AND, "$or": B.OR, "$xor": B.XOR, "$xnor": lambda x, y: B.XOR(x, y) ^ 1}[t]
        return {"Y": [f(x, y) for x, y in zip(a, b)]}
    if t == "$mux":
        a, b, s = get("A"), get("B"), get("S")[0]
        return {"Y": [B.MUX(s, x, y) for x, y in zip(a, b)]}
    if t.startswith("$reduce_") or t in ("$logic_not",):
        a = get("A")
        if t == "$reduce_and":
            r = 1
            for x in a: r = B.AND(r, x)
        elif t in ("$reduce_or", "$reduce_bool"):
            r = 0
            for x in a: r = B.OR(r, x)
        elif t in ("$reduce_xor", "$reduce_xnor"):
            r = 0
            for x in a: r = B.XOR(r, x)
            if t == "$reduce_xnor": r ^= 1
        else:
            r = 0
            for x in a: r = B.OR(r, x)
            r ^= 1
        return {"Y": [r] + [0] * (yw - 1)}
    if t in ("$logic_and", "$logic_or"):
        def red(v):
            r = 0
            for x in v: r = B.OR(r, x)
            return r
        a, b = red(get("A")), red(get("B"))
        return {"Y": [(B.AND(a, b) if t == "$logic_and" else B.OR(a, b))] + [0] * (yw - 1)}
    if t in ("$eq", "$ne", "$lt", "$le", "$gt", "$ge"):
        w = max(len(get("A")), len(get("B")))
        a, b = _ext(get("A"), w, sa), _ext(get("B"), w, sb)
        if t in ("$eq", "$ne"):
            r = 1
            for x, y in zip(a, b): r = B.AND(r, B.XOR(x, y) ^ 1)
            return {"Y": [r ^ (1 if t == "$ne" else 0)] + [0] * (yw - 1)}
        signed = sa and sb
        if signed:                                                  # flip sign bits: signed compare == unsigned compare of biased values
            a, b = a[:-1] + [a[-1] ^ 1], b[:-1] + [b[-1] ^ 1]
        diff, carry = _add(B, a, [x ^ 1 for x in b], 1)            # a - b: carry out = (a >= b) unsigned
        ge, lt = carry, carry ^ 1
        eq = 1
        for x, y in zip(a, b): eq = B.AND(eq, B.XOR(x, y) ^ 1)
        r = {"$lt": lt, "$ge": ge, "$le": B.OR(lt, eq), "$gt": B.OR(lt, eq) ^ 1}[t]
        return {"Y": [r] + [0] * (yw - 1)}
    if t in ("$add", "$sub"):
        a, b = _ext(get("A"), yw, sa), _ext(get("B"), yw, sb)
        if t == "$sub":
            s, _ = _add(B, a, [x ^ 1 for x in b], 1)
        else:
            s, _ = _add(B, a, b, 0)
        return {"Y": s}
    if t == "$neg":
        a = _ext(get("A"), yw, sa)
        s, _ = _add(B, [0] * yw, [x ^ 1 for x in a], 1)
        return {"Y": s}
    if t == "$mul":
        a, b = _ext(get("A"), yw, sa), _ext(get("B"), yw, sb)
        acc = [0] * yw
        for i in range(yw):
            row = [0] * i + [B.AND(a[j], b[i]) for j in range(yw - i)]
            acc, _ = _add(B, acc, row, 0)
        return {"Y": acc}
    if t in ("$shl", "$shr", "$sshl", "$sshr"):
        a = _ext(get("A"), yw, sa if t in ("$sshr",) else False) if t != "$shl" else _ext(get("A"), yw, sa)
        sh = get("B")
        right = t in ("$shr", "$sshr")
        fill = a[-1] if t == "$sshr" else 0
        cur = a
        for i, sbit in enumerate(sh):
            amt = 1 << i
            if amt >= yw:
                moved = [fill] * yw
            elif right:
                moved = cur[amt:] + [fill] * amt
            else:
                moved = [0] * amt + cur[:yw - amt]
            cur = [B.MUX(sbit, x, y) for x, y in zip(cur, moved)]
        return {"Y": cur}
    raise Unsupported(f"cell type {t}: reduce it with `techmap; opt` or use evohdl.eda.flow (flops, memories, $div/$mod/$pow/$pmux are not bit-blasted here)")


_OUT_PORTS = {"Y", "Q"}


def _blast_module(d: YDesign, m: YModule, B: _Blaster, in_lits: Dict[int, int], inst_cb=None, warnings=None):
    """Evaluate module m in arena B. in_lits: input bit id -> literal. inst_cb(cell_name, cell, port_literals) -> {output port: literals}
    evaluates a child instance (hierarchy); returns {bit id: literal} for every driven bit."""
    lit: Dict[object, int] = {"0": 0, "1": 1, "x": 0, "z": 0}
    lit.update(in_lits)
    pending = list(m.cells.items())

    def in_ports(c):
        pd = c.get("port_directions")
        if pd:
            return [p for p, dr in pd.items() if dr == "input"]
        if c["type"] in d.modules:
            ch = d.modules[c["type"]]
            return [p for p, (dr, _) in ch.ports.items() if dr == "input"]
        return [p for p in c["connections"] if p not in _OUT_PORTS]

    def out_ports(c):
        pd = c.get("port_directions")
        if pd:
            return [p for p, dr in pd.items() if dr != "input"]
        if c["type"] in d.modules:
            return [p for p, (dr, _) in d.modules[c["type"]].ports.items() if dr == "output"]
        return [p for p in c["connections"] if p in _OUT_PORTS]
    while pending:
        nxt = []
        progressed = False
        for cn, c in pending:
            ports = in_ports(c)
            if not all(all(isinstance(b, str) or b in lit for b in c["connections"][p]) for p in ports if p in c["connections"]):
                nxt.append((cn, c)); continue
            get = lambda p, c=c: [lit[b] if not isinstance(b, str) else lit.get(b, 0) for b in c["connections"].get(p, [])]
            if c["type"] in d.modules:
                outs = inst_cb(cn, c, {p: get(p) for p in ports})
            else:
                outs = _cell_outputs(B, c["type"], c, get)
            for p, lits in outs.items():
                for b, l in zip(c["connections"].get(p, []), lits):
                    if not isinstance(b, str):
                        lit[b] = l
            progressed = True
        if not progressed:
            undriven = {b for cn, c in nxt for p in in_ports(c) for b in c["connections"].get(p, []) if not isinstance(b, str) and b not in lit}
            raise ValueError(f"module {m.name}: combinational loop or undriven nets (bits {sorted(undriven)[:8]}...)")
        pending = nxt
    return lit


# ------------------------------------------------------------------------------------------------------------------------------ flat elaboration
def _port_names(m: YModule):
    ins, outs = [], []
    for pn, (dr, bits) in m.ports.items():
        names = [pn] if len(bits) == 1 else [f"{pn}[{i}]" for i in range(len(bits))]
        (ins if dr == "input" else outs).append((pn, names, bits))
    return ins, outs


class _Flat:
    def __init__(self, d: YDesign, top: str):
        self.d, self.top = d, top
        self.lib = native.load()
        tm = d.modules[top]
        self.in_names = [n for _, names, _ in _port_names(tm)[0] for n in names]
        self.out_names = [n for _, names, _ in _port_names(tm)[1] for n in names]
        self.h = self.lib.evo_aig_new_arena(len(self.in_names), 1 << 16)
        self.B = _Blaster(self.h)
        self.templates: Dict[str, NativeAig] = {}              # leaf module signature -> template arena
        self.segments: List[tuple] = []                        # (first_var, end_var, block label)
        self.warn: List[str] = []
        self.leaf_instances: Dict[str, int] = {}
        self.stats = {"instances": 0, "template_stamps": 0}

    def template(self, mod: YModule) -> NativeAig:
        t = self.templates.get(mod.sig)
        if t is not None:
            return t
        ins, outs = _port_names(mod)
        nin = sum(len(b) for _, _, b in ins)
        h = self.lib.evo_aig_new_arena(nin, 1 << 12)
        B = _Blaster(h)
        in_lits, k = {}, 0
        for _, _, bits in ins:
            for b in bits:
                in_lits[b] = (1 + k) * 2; k += 1
        lit = _blast_module(self.d, mod, B, in_lits)
        for _, _, bits in outs:
            for b in bits:
                self.lib.evo_aig_add_output(h, lit.get(b, 0) if not isinstance(b, str) else {"0": 0, "1": 1}.get(b, 0))
        t = self.templates[mod.sig] = NativeAig(h, [], [], [])
        return t

    def elab(self, mod: YModule, in_port_lits: Dict[str, List[int]], path: str) -> Dict[str, List[int]]:
        """Instantiate `mod`; in_port_lits: input port -> literals in the flat arena. Returns output port -> literals."""
        self.stats["instances"] += 1
        ins, outs = _port_names(mod)
        if not mod.children:                                    # leaf module: one C++ stamp = one partition block
            t = self.template(mod)
            flat_in = [l for pn, _, bits in ins for l in in_port_lits[pn]]
            ia = (native.C.c_int * max(1, len(flat_in)))(*flat_in)
            nout = sum(len(b) for _, _, b in outs)
            oa = (native.C.c_int * max(1, nout))()
            rg = (native.C.c_int * 2)()
            self.lib.evo_aig_stamp(self.h, t.h, ia, oa, rg)
            self.segments.append((rg[0], rg[1], mod.sig + "@" + path))
            self.stats["template_stamps"] += 1
            res, k = {}, 0
            for pn, _, bits in outs:
                res[pn] = [oa[k + i] for i in range(len(bits))]; k += len(bits)
            return res
        in_lits = {}
        for pn, _, bits in ins:
            for b, l in zip(bits, in_port_lits[pn]):
                in_lits[b] = l
        def inst_cb(cn, c, port_lits):
            child = self.d.modules[c["type"]]
            return self.elab(child, port_lits, path + "/" + cn)

        # own-logic segments: every node created between child instantiations belongs to this instance's own logic
        lit = _blast_module(self.d, mod, self.B, in_lits, inst_cb)
        res = {}
        for pn, _, bits in outs:
            res[pn] = [lit.get(b, 0) if not isinstance(b, str) else {"0": 0, "1": 1}.get(b, 0) for b in bits]
        return res


def synthesize_hierarchy(d: YDesign, lib, top: str, jobs: int = 1, effort: int = 1, max_block_ands: int = 200000, verify: str = "cutpoint",
                         log=None) -> dict:
    from evohdl.eda.scale import run_scale_flow
    from evohdl.eda.sta import Constraints, analyze
    log = log or (lambda *_: None)
    T0 = time.time()
    sigs = compute_signatures(d, lib)
    if top not in d.modules:
        raise KeyError(f"top module {top!r} not in {list(d.modules)}")
    flat = _Flat(d, top)
    tm = d.modules[top]
    ins, outs = _port_names(tm)
    in_port_lits, k = {}, 0
    for pn, names, bits in ins:
        in_port_lits[pn] = [(1 + k + i) * 2 for i in range(len(bits))]; k += len(bits)
    t = time.time()
    res_ports = flat.elab(tm, in_port_lits, top)
    for pn, names, bits in outs:
        for l in res_ports[pn]:
            flat.lib.evo_aig_add_output(flat.h, l)
    nat = NativeAig(flat.h, flat.in_names, [], flat.out_names)
    flat_aig = native.from_native(nat)
    t_elab = time.time() - t
    # partition: one block per stamped leaf instance, one per contiguous own-logic run; block ids follow creation order
    info, kind, f0, f1, outs_arr, _, _ = native.export_arrays(nat)
    n = len(kind)
    blk = np.zeros(n, dtype=np.int64)
    cuts = sorted({s for s, e, _ in flat.segments} | {e for s, e, _ in flat.segments} | {1})
    seg_id = np.zeros(n, dtype=np.int64)
    bounds = np.asarray(cuts + [n], dtype=np.int64)
    # own-logic runs between stamps get their own ids automatically: every boundary starts a new block
    blk = np.searchsorted(bounds, np.arange(n), side="right") - 1
    log(f"  flat AIG: {info['ands']:,} ANDs, {flat.stats['instances']} module instances, {flat.stats['template_stamps']} stamped leaf blocks, {len(bounds)} partition runs")
    res = run_scale_flow(flat_aig, lib, top, max_block_ands=max_block_ands, effort=effort, jobs=jobs, hier=False, dedup=True, verify=verify, part=blk, log=log)
    # modules / ILM / certificate
    labels = {s: lab for s, e, lab in flat.segments}
    blocks = []
    ilm = {}
    uniq_nl = res["unique_netlists"]
    for i, nl in enumerate(uniq_nl):
        cons = Constraints(period=10.0, clock_port=nl.clock)
        rep = analyze(nl, lib, cons)
        arr = {e["endpoint"]: round(e["arrival"], 4) for e in rep.endpoints if e["kind"] == "output"}
        capin = {}
        for c in nl.cells:
            lc = lib.cells[c.type]
            for p in lc.input_pins:
                net = nl.resolve(c.pins[p])
                if net in nl.inputs:
                    capin[net] = capin.get(net, 0.0) + lc.pins[p].capacitance
        ilm[i] = {"inputs": len(nl.inputs), "outputs": len(nl.outputs), "cells": len(nl.cells), "area": round(nl.area(lib), 3),
                  "input_cap_pf": {k: round(v, 5) for k, v in sorted(capin.items())}, "output_arrival_ns": dict(sorted(arr.items())),
                  "worst_arrival_ns": max(arr.values()) if arr else 0.0}
    rep_of = res["block_rep"]
    counts: Dict[int, int] = {}
    for r in rep_of:
        counts[r] = counts.get(r, 0) + 1
    for i in range(len(uniq_nl)):
        blocks.append({"unique_block": i, "instances": counts.get(i, 0), "block_lec": res["unique_block_status"][i], "ilm": ilm[i]})
    cert = {"design": "yosys-json", "top": top, "library_hash": lib_hash(lib), "module_signatures": sigs, "blocks": blocks,
            "cutpoint_lec": (res["cutpoint"] or {}).get("status", res["verified"]), "cutpoint_detail": res["cutpoint"],
            "block_lec": res["block_lec"], "ands": res["ands"], "cells": res["cells"], "area": res["area"]}
    mods = {n_: {"signature": sigs[n_], "children": sorted({d.modules[n_].cells[c]["type"] for c in d.modules[n_].children}),
                 "leaf": not d.modules[n_].children} for n_ in d.order}
    by_sig: Dict[str, List[str]] = {}
    for n_ in d.order:
        by_sig.setdefault(sigs[n_], []).append(n_)
    return {"netlist": res["netlist"], "certificate": cert, "ilm": ilm, "modules": mods, "order": list(d.order),
            "dedup": {"module_instances": flat.stats["instances"], "unique_modules": len(by_sig), "identical_module_groups": [v for v in by_sig.values() if len(v) > 1],
                      "partition_blocks": res["blocks"], "unique_blocks": res["unique_blocks"], "stamped_leaf_blocks": flat.stats["template_stamps"]},
            "flat_aig": flat_aig, "scale": {k_: v for k_, v in res.items() if k_ not in ("netlist", "unique_netlists")},
            "seconds": time.time() - T0, "elaboration_seconds": t_elab, "warnings": flat.warn + d.warnings}


def write_certificate(res: dict, path) -> None:
    json.dump(res["certificate"], open(path, "w"), indent=1, default=str)
