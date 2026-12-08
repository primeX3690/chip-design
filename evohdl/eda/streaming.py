"""
streaming.py -- block generators built straight in the C++ packed arena (no per-node Python objects) for the 10M-gate streaming flow.

    csa_plan(n, rows_per_block)        -> list of (r0, r1, kind) blocks of an n x n unsigned carry-save array multiplier (+ final adder)
    csa_block(n, r0, r1, kind)         -> (NativeAig, in_names, out_names)   (names are LOCAL port names; the plan wires them together)
    signature(nat)                     -> 128-bit content hash (hex) used to recognise identical blocks (middle blocks of the array are identical)
    mac_block(w)                       -> (NativeAig, in_names, out_names) one w x w multiply-accumulate (y = a*b + c), the repeated SoC tile

The wiring of the multiplier plan: block k reads a[*] and its own b rows, plus `si/ci` = the `so/co` of block k-1; block outputs `p[...]` are final
product bits.  `csa_reference(n, a, b)` is the arithmetic ground truth used by the end-to-end simulation.
"""
from __future__ import annotations

import ctypes as C
from typing import List, Tuple

import numpy as np

from evohdl.eda import native
from evohdl.eda.native import NativeAig


def csa_plan(n: int, rows_per_block: int) -> List[Tuple[int, int, int]]:
    blocks, r0 = [], 0
    while r0 < n:
        r1 = min(n, r0 + rows_per_block)
        blocks.append((r0, r1, 0)); r0 = r1
    blocks.append((0, 0, 1))
    return blocks


def csa_names(n: int, r0: int, r1: int, kind: int) -> Tuple[List[str], List[str]]:
    if kind == 1:
        return [f"si[{j}]" for j in range(n)] + [f"ci[{j}]" for j in range(n)], ["p[%d]" % (n - 1)] + [f"p[{n + k}]" for k in range(n)]
    ins = [f"a[{j}]" for j in range(n)] + [f"b[{i}]" for i in range(r0, r1)]
    if r0 > 0:
        ins += [f"si[{j}]" for j in range(n)] + [f"ci[{j}]" for j in range(n)]
    outs = [f"p[{i - 1}]" for i in range(max(r0, 1), r1)] + [f"so[{j}]" for j in range(n)] + [f"co[{j}]" for j in range(n)]
    return ins, outs


def csa_block(n: int, r0: int, r1: int, kind: int):
    lib = native.load()
    ins, outs = csa_names(n, r0, r1, kind)
    h = lib.evo_gen_csa(n, r0, r1, kind)
    return NativeAig(h, ins, [], outs), ins, outs


def signature(nat: NativeAig) -> str:
    out = (C.c_uint64 * 2)()
    native.load().evo_aig_sig(nat.h, out)
    return f"{out[0]:016x}{out[1]:016x}"


def mac_block(w: int):
    """y = a*b + c (c is 2w bits): one repeated tile of an SoC / MAC array, generated once."""
    from evohdl.eda.gen_designs import gen_mac_farm
    g = gen_mac_farm(1, w)
    nat = native.to_native(g)
    return nat, [nm for nm, _ in g.inputs], [nm for nm, _ in g.outputs]


def csa_reference(n: int, a: int, b: int) -> int:
    return a * b


# ---------------------------------------------------------------------------------------------------------------------------------
# streaming flow: generate -> (dedup) -> synthesise unique blocks -> emit HIERARCHICAL Verilog -> free; verify at the end
# ---------------------------------------------------------------------------------------------------------------------------------
import hashlib
import math
import random
import re
import time


def _san_ports(nl) -> dict:
    """Port name -> Verilog identifier, exactly as Netlist.to_verilog assigns them (inputs first, then outputs, collisions suffixed)."""
    names, used = {}, set()
    for n in list(nl.inputs) + list(nl.outputs):
        if n in names:
            continue
        base = re.sub(r"[^A-Za-z0-9_]", "_", n)
        if not re.match(r"[A-Za-z_]", base):
            base = "n_" + base
        cand, k = base, 1
        while cand in used:
            k += 1; cand = f"{base}_{k}"
        used.add(cand); names[n] = cand
    return names


def _gnet(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", s)


class _Module:
    def __init__(self, name, nl, status, aig_ands, cells, area, ports):
        self.name, self.nl, self.status, self.ands, self.cells, self.area, self.ports = name, nl, status, aig_ands, cells, area, ports
        self.sim_aig = None
        self.io = ([], [])                              # canonical (first-seen) local port names, positional


def _synth_unique(nat, lib, name, effort, conflict_limit):
    from evohdl.eda.flow import verify
    from evohdl.eda.opt import optimize
    from evohdl.eda.techmap import techmap
    g = native.from_native(nat)
    og = optimize(g.cleanup(), effort=effort)
    nl = techmap(og, lib, "area", name)
    st = verify(g, nl.to_aig(lib), conflict_limit).status
    return g.num_ands(), nl, st


def _sim_module(m: _Module, lib):
    if m.sim_aig is None:
        m.sim_aig = m.nl.to_aig(lib)
    return m.sim_aig


def run_streaming(design: str, gates: int, lib, block_ands: int = 60000, effort: int = 1, vectors: int = 64, out_path=None,
                  conflict_limit: int = 20000, seed: int = 7, log=None) -> dict:
    """design: 'multiplier' (flat n x n carry-save array multiplier cut into row blocks) | 'soc' (K identical MAC16 tiles).
    Blocks are generated in the C++ arena one at a time, hashed, synthesised only when new, and freed; the output is hierarchical Verilog
    (one module per unique block + a top of instances), so memory and time are bounded by the number of UNIQUE blocks."""
    log = log or (lambda *_: None)
    T0 = time.time(); stage = {}
    rng = random.Random(seed)
    mods = {}                              # signature -> _Module
    inst_lines: List[str] = []
    audit = {"driven": 0, "multi_driven": 0, "undriven_read": 0}
    sim = {"ok": True, "vectors": vectors}
    tmp = None
    if design == "multiplier":
        probe, _, _ = csa_block(64, 8, 16, 0)
        c = probe.info()["ands"] / (8 * 64.0); del probe
        n = max(8, int(math.sqrt(gates / c)))
        R = max(1, int(block_ands / (c * n)))
        plan = csa_plan(n, R)
        log(f"  multiplier n={n} ({c:.1f} AND/cell), {len(plan)} blocks of <= {R} rows (~{int(c * n * R):,} ANDs each)")
        total_ands = 0
        gen_t = syn_t = 0.0
        driven = {}
        top_in = [f"a_{j}" for j in range(n)] + [f"b_{j}" for j in range(n)]
        top_out = [f"p_{k}" for k in range(2 * n)]
        wires = []
        A = [rng.getrandbits(n) for _ in range(vectors)]; B = [rng.getrandbits(n) for _ in range(vectors)]
        pat = lambda vals, j: sum(((v >> j) & 1) << k for k, v in enumerate(vals))
        nets = {f"a_{j}": pat(A, j) for j in range(n)}; nets.update({f"b_{j}": pat(B, j) for j in range(n)})
        prod = {}
        for k, (r0, r1, kind) in enumerate(plan):
            t = time.time(); nat, ins, outs = csa_block(n, r0, r1, kind); sig = signature(nat); total_ands += nat.info()["ands"]; gen_t += time.time() - t
            if sig not in mods:
                t = time.time()
                nm = f"evo_blk_{len(mods)}_{sig[:6]}"
                a_, nl, st = _synth_unique(nat, lib, nm, effort, conflict_limit)
                mods[sig] = _Module(nm, nl, st, a_, len(nl.cells), nl.area(lib), _san_ports(nl))
                mods[sig].io = (list(ins), list(outs))
                syn_t += time.time() - t
                log(f"  new unique block {len(mods)} (#{k}: rows {r0}..{r1}, kind {kind}): {a_:,} ANDs -> {len(nl.cells):,} cells, block LEC {st}")
            del nat
            m = mods[sig]
            conn = {}
            for nmi in ins:
                if nmi.startswith("a["): g_ = "a_" + nmi[2:-1]
                elif nmi.startswith("b["): g_ = "b_" + nmi[2:-1]
                elif nmi.startswith("si["): g_ = f"s{k - 1}_" + nmi[3:-1]
                elif nmi.startswith("ci["): g_ = f"c{k - 1}_" + nmi[3:-1]
                conn[nmi] = g_
                if g_[0] in "sc" and g_[1].isdigit():
                    audit["undriven_read"] += 0 if g_ in driven else 1
            for nmo in outs:
                if nmo.startswith("p["): g_ = "p_" + nmo[2:-1]
                elif nmo.startswith("so["): g_ = f"s{k}_" + nmo[3:-1]
                else: g_ = f"c{k}_" + nmo[3:-1]
                conn[nmo] = g_
                if g_ in driven: audit["multi_driven"] += 1
                driven[g_] = 1; audit["driven"] += 1
                if g_[0] in "sc" and g_[1].isdigit(): wires.append(g_)
            cin, cout = m.io                                   # positional port correspondence with the module's canonical names
            inst_lines.append(f"  {m.name} u{k} (" + ", ".join(f".{m.ports[cl]}({conn[l]})" for cl, l in list(zip(cin, ins)) + list(zip(cout, outs))) + ");")
            # end-to-end simulation of this instance with the shared net values (only boundary nets of the previous block are retained)
            ma = _sim_module(m, lib)
            res = ma.simulate({cl: nets[conn[l]] for cl, l in zip(cin, ins)}, {}, vectors)[0]
            for cl, l in zip(cout, outs):
                nets[conn[l]] = res[cl]
            for nmo in outs:
                if nmo.startswith("p["): prod[conn[nmo]] = nets[conn[nmo]]
            if k > 0:                                       # boundary nets of block k-1 are dead now
                for j in range(n):
                    nets.pop(f"s{k - 1}_{j}", None); nets.pop(f"c{k - 1}_{j}", None)
        for kv in range(vectors):
            val = sum(((prod[f"p_{i}"] >> kv) & 1) << i for i in range(2 * n))
            if val != A[kv] * B[kv]:
                sim["ok"] = False
        stage["generate"] = gen_t; stage["synthesise_unique"] = syn_t
        top_ports = (top_in, top_out)
        n_inst = len(plan); extra = {"n": n, "rows_per_block": R}
        wire_names = wires
    elif design == "soc":
        tile, ins, outs = mac_block(16)
        tile_ands = tile.info()["ands"]
        K = max(1, gates // tile_ands)
        t = time.time(); sig = signature(tile)
        a_, nl, st = _synth_unique(tile, lib, f"evo_tile_{sig[:6]}", effort, conflict_limit)
        m = mods[sig] = _Module(f"evo_tile_{sig[:6]}", nl, st, a_, len(nl.cells), nl.area(lib), _san_ports(nl))
        m.io = (list(ins), list(outs))
        stage["synthesise_unique"] = time.time() - t
        log(f"  soc: {K:,} x MAC16 tiles ({tile_ands:,} ANDs each) -> 1 unique module, block LEC {st}")
        top_in, top_out = [], []
        t = time.time(); total_ands = K * tile_ands
        for k in range(K):
            conn = {}
            for nmi in ins:
                g_ = f"u{k}_" + _gnet(nmi); conn[nmi] = g_; top_in.append(g_)
            for nmo in outs:
                g_ = f"u{k}_" + _gnet(nmo); conn[nmo] = g_; top_out.append(g_); audit["driven"] += 1
            inst_lines.append(f"  {m.name} u{k} (" + ", ".join(f".{m.ports[l]}({conn[l]})" for l in list(ins) + list(outs)) + ");")
        stage["emit"] = time.time() - t
        ma = _sim_module(m, lib)
        samp = min(K, 16)
        for _ in range(samp):                                # sampled instances against integer arithmetic: y = a*b + c
            av = [rng.getrandbits(16) for _ in range(vectors)]; bv = [rng.getrandbits(16) for _ in range(vectors)]; cv = [rng.getrandbits(32) for _ in range(vectors)]
            pats = {}
            for nmi in ins:
                idx = int(re.search(r"\[(\d+)\]", nmi).group(1)); src = av if "_a[" in nmi else bv if "_b[" in nmi else cv
                pats[nmi] = sum(((v >> idx) & 1) << kk for kk, v in enumerate(src))
            res = ma.simulate(pats, {}, vectors)[0]
            for kv in range(vectors):
                y = sum(((res[o] >> kv) & 1) << int(re.search(r"\[(\d+)\]", o).group(1)) for o in outs)
                if y != (av[kv] * bv[kv] + cv[kv]) % (1 << 32):
                    sim["ok"] = False
        top_ports = (top_in, top_out); n_inst = K; extra = {"tiles": K}; wire_names = []
    else:
        raise ValueError(design)
    # ---- hierarchical Verilog
    t = time.time()
    vbytes = 0
    if out_path:
        with open(out_path, "w") as f:
            for m in mods.values():
                m.nl.name = m.name
                txt = m.nl.to_verilog(lib); f.write(txt); vbytes += len(txt)
            ports = top_ports[0] + top_ports[1]
            head = f"module evo_top ({', '.join(ports)});\n" + "".join(f"  input {p};\n" for p in top_ports[0]) + "".join(f"  output {p};\n" for p in top_ports[1])
            f.write(head); vbytes += len(head)
            for w in wire_names:
                f.write(f"  wire {w};\n"); vbytes += len(w) + 9
            for ln in inst_lines:
                f.write(ln + "\n"); vbytes += len(ln) + 1
            f.write("endmodule\n")
    stage["write_verilog"] = time.time() - t
    blk_status = {sg: m.status for sg, m in mods.items()}
    all_eq = all(s == "EQUIVALENT" for s in blk_status.values())
    flat_cells = sum(m.cells for m in mods.values())
    inst_per_mod = {}
    res = {
        "design": design, "gates_requested": gates, "and_nodes": total_ands, "instances": n_inst, "unique_modules": len(mods),
        "unique_cells": flat_cells, "unique_area": sum(m.area for m in mods.values()),
        "block_lec": "EQUIVALENT" if all_eq else "FAILED", "end_to_end_sim": "PASS" if sim["ok"] else "FAIL", "sim_vectors": vectors,
        "net_audit": audit, "stage_seconds": {k: round(v, 2) for k, v in stage.items()}, "seconds": round(time.time() - T0, 2),
        "peak_rss_mb": round(_rss(), 1), "verilog_bytes": vbytes, "out": str(out_path) if out_path else None, **extra,
    }
    res["cutpoint_lec"] = ("BLOCK_PROOFS_EQUIVALENT + END_TO_END_SIM_PASS" if all_eq and sim["ok"] else "FAILED")
    return res


def _rss() -> float:
    from evohdl.eda.scale import _rss_mb
    return _rss_mb()
