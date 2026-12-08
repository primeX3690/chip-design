"""
scale.py -- memory-bounded, partitioned synthesis for 1M..10M-gate designs (combinational designs; latches are rejected).

    res = run_scale_flow(aig, lib, max_block_ands=60000, jobs=1, hier=True)
    res["netlist"], res["area"], res["cells"], res["blocks"], res["unique_blocks"], res["verified"], res["peak_rss_mb"] ...

Pipeline
  1. Import the AIG into the packed C++ graph (<= 16 B/node) and read it back as flat numpy arrays (no per-node Python objects).
  2. Partition.  hier=True first splits the design into connected components (independent sub-modules / repeated instances); any block
     bigger than `max_block_ands` -- or the whole design if it is one component -- is cut by the multilevel ACYCLIC partitioner
     (native/partition.hpp).  A caller that knows the RTL hierarchy can pass `part={and_var: block_id}` explicitly (block ids must be
     monotone along every wire, as the partitioner guarantees).
  3. Each block becomes its own small AIG (leaves -> inputs, nodes with outside fanout -> outputs).  Blocks are canonicalised and hashed:
     structurally identical blocks (repeated modules such as MAC arrays / multi-core tiles) are optimised, mapped and verified ONCE and
     instantiated N times (dedup=True).
  4. Unique blocks: C++ optimise + C++ mapper, run serially or in a fork pool (jobs).
  5. Stitch the per-block netlists into one flat netlist (cells get unique names, internal nets a block prefix).
  6. Verify.  Compositional LEC is sound by construction: block function == mapped block function for every unique block, and blocks
     are connected exactly as the original nodes were.  verify='global' additionally runs the SAT-sweeping miter on the stitched
     netlist against the original (needs RAM proportional to the design).
Peak memory is governed by the largest block, not by the design.
"""
from __future__ import annotations

import hashlib
import multiprocessing as mp
import time
from typing import Dict, List, Optional

import numpy as np

from evohdl.eda import native
from evohdl.eda.aig import Aig
from evohdl.eda.liberty import Library
from evohdl.eda.netlist import CONST0, CONST1, NCell, Netlist


def _rss_mb() -> float:
    """Peak resident set (MB) of this process + finished children. Linux/macOS: resource; Windows: peak working set via ctypes."""
    try:
        import resource
        import sys
        a = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss + resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        return a / (1024.0 * 1024.0 if sys.platform == "darwin" else 1024.0)
    except ImportError:
        pass
    try:                                                     # Windows
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
        pmc = PMC(); pmc.cb = ctypes.sizeof(PMC)
        ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
        return pmc.PeakWorkingSetSize / (1024.0 * 1024.0)
    except Exception:
        return 0.0


# ------------------------------------------------------------------------------------------------------------ partitioning
def _components(f0: np.ndarray, f1: np.ndarray, ands: np.ndarray) -> np.ndarray:
    """Connected component id (by first AND node) for every AND node (union over fanin edges between AND nodes only)."""
    n = len(f0)
    parent = np.arange(n, dtype=np.int64)
    is_and = np.zeros(n, bool); is_and[ands] = True

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for v in ands.tolist():
        for l in (f0[v], f1[v]):
            u = int(l) >> 1
            if is_and[u]:
                a, b = find(u), find(v)
                if a != b:
                    parent[max(a, b)] = min(a, b)
    comp = np.full(n, -1, dtype=np.int64)
    for v in ands.tolist():
        comp[v] = find(v)
    return comp


def _split_big(nat, kind, f0, f1, ands, k):
    out = np.zeros(max(1, len(ands)), dtype=np.int32)
    stats = np.zeros(4, dtype=np.int64)
    native._lib.evo_partition_ml(nat.h, int(k), 0.08, 6, native._ptr(out), native._ptr(stats))
    return out[: len(ands)], int(stats[0])


def make_partition(kind, f0, f1, nat, max_block_ands: int, hier: bool, log=None):
    """Returns (block id per var, -1 for non-AND), number of blocks."""
    n = len(kind)
    ands = np.flatnonzero(kind == native.K_A)
    blk = np.full(n, -1, dtype=np.int32)
    if len(ands) == 0:
        return blk, 0
    if hier:
        comp = _components(f0, f1, ands)
        ids, inv, cnt = np.unique(comp[ands], return_inverse=True, return_counts=True)
        if len(ids) > 1:
            if log: log(f"  hierarchy: {len(ids)} connected components (largest {cnt.max()}, smallest {cnt.min()})")
            nb = 0
            small_mask = cnt < max(64, max_block_ands // 40)
            cid = np.zeros(len(ids), dtype=np.int64)
            # big components: one block each (split further below if too large); small ones are binned in index order
            acc = 0; sb = -1
            for i in range(len(ids)):
                if small_mask[i]:
                    if sb < 0 or acc + cnt[i] > max_block_ands:
                        sb = nb; nb += 1; acc = 0
                    acc += cnt[i]; cid[i] = sb
                else:
                    cid[i] = nb; nb += 1
            blk[ands] = cid[inv]
            # refine over-sized blocks
            sizes = np.bincount(blk[ands], minlength=nb)
            nxt = nb
            for b in np.flatnonzero(sizes > max_block_ands).tolist():
                members = np.flatnonzero(blk == b)
                kk = int(np.ceil(len(members) / max_block_ands))
                # partition the sub-design alone: rebuild a tiny AIG view
                sub, _ = _extract(kind, f0, f1, members, np.ones(len(members), bool), blk, "x")
                sn = native.to_native(sub)
                part, _c = _split_big(sn, None, None, None, np.flatnonzero(np.asarray([k == "a" for k in sub.kind])), kk)
                for j, v in enumerate(members.tolist()):
                    blk[v] = nxt + int(part[j])
                nxt += kk
            # compact ids keeping order of first appearance
            used = np.unique(blk[ands])
            remap = {int(b): i for i, b in enumerate(used.tolist())}
            blk[ands] = np.asarray([remap[int(b)] for b in blk[ands].tolist()], dtype=np.int32)
            return blk, len(used)
    k = max(1, int(np.ceil(len(ands) / max_block_ands)))
    if k == 1:
        blk[ands] = 0
        return blk, 1
    part, _ = _split_big(nat, kind, f0, f1, ands, k)
    blk[ands] = part
    return blk, k


# ------------------------------------------------------------------------------------------------------------ block extraction
def _extract(kind, f0, f1, members: np.ndarray, ext_needed: np.ndarray, blk, tag):
    """Sub-AIG of `members` (sorted AND vars). Returns (aig, leaves) with inputs i0.. = leaves (parent vars, by first use) and outputs o0..
    = members flagged in `ext_needed` (aligned with members)."""
    nm = len(members)
    a = (f0[members] >> 1).astype(np.int64); b = (f1[members] >> 1).astype(np.int64)
    inblk = np.zeros(len(kind), bool); inblk[members] = True
    seq = np.empty(2 * nm, dtype=np.int64); seq[0::2] = a; seq[1::2] = b
    cand = seq[(~inblk[seq]) & (seq > 0)]
    if len(cand):
        uniq, first = np.unique(cand, return_index=True)
        leaves = uniq[np.argsort(first, kind="stable")]
    else:
        leaves = np.zeros(0, dtype=np.int64)
    nl = len(leaves)
    loc = np.zeros(len(kind), dtype=np.int64)
    loc[leaves] = 1 + np.arange(nl)
    loc[members] = 1 + nl + np.arange(nm)

    def mp_lit(l):
        l = l.astype(np.int64)
        return loc[l >> 1] * 2 + (l & 1)
    g0, g1 = mp_lit(f0[members]), mp_lit(f1[members])
    lo, hi = np.minimum(g0, g1), np.maximum(g0, g1)
    g = Aig()
    g.kind = ["c"] + ["i"] * nl + ["a"] * nm
    g.f0 = [0] * (1 + nl) + lo.tolist()
    g.f1 = [0] * (1 + nl) + hi.tolist()
    g._skey = [None] * (1 + nl) + list(zip(g.f0[1 + nl:], g.f1[1 + nl:]))
    g.strash = {k: (1 + nl + i) * 2 for i, k in enumerate(g._skey[1 + nl:])}
    g.inputs = [(f"i{j}", (1 + j) * 2) for j in range(nl)]
    outs = np.flatnonzero(ext_needed) if len(ext_needed) else np.zeros(0, dtype=np.int64)
    g.outputs = [(f"o{j}", (1 + nl + int(m)) * 2) for j, m in enumerate(outs.tolist())]
    return g, leaves


def _signature(g: Aig) -> bytes:
    h = hashlib.blake2b(digest_size=20)
    h.update(np.asarray([len(g.inputs), len(g.outputs)], np.int64).tobytes())
    h.update(np.asarray(g.f0, np.int32).tobytes()); h.update(np.asarray(g.f1, np.int32).tobytes())
    h.update(np.asarray([l for _, l in g.outputs], np.int32).tobytes())
    return h.digest()


# ------------------------------------------------------------------------------------------------------------ per-block work
_JOB = {}


def _work(i):
    from evohdl.eda.flow import verify
    from evohdl.eda.opt import optimize
    from evohdl.eda.techmap import techmap
    g = _JOB["blocks"][i]
    lib, effort, do_verify, cl = _JOB["lib"], _JOB["effort"], _JOB["verify"], _JOB["conflict_limit"]
    t0 = time.time()
    og = optimize(g.cleanup(), effort=effort)
    nl = techmap(og, lib, "area", f"blk{i}")
    status = "SKIPPED"
    if do_verify:
        status = verify(g, nl.to_aig(lib), cl).status
    return i, nl, status, og.num_ands(), time.time() - t0


def _instantiate(out: Netlist, nlb: Netlist, tag: str, leaf_nets: List[str], lib: Library, counter: List[int]) -> Dict[str, str]:
    """Copy block netlist `nlb` into `out`; returns output-port -> global net."""
    rename: Dict[str, str] = {CONST0: CONST0, CONST1: CONST1}
    for j, nm in enumerate(nlb.inputs):
        rename[nm] = leaf_nets[int(nm[1:])] if nm.startswith("i") else nm
    res = nlb.resolve

    def rn(net):
        net = res(net)
        r = rename.get(net)
        if r is None:
            r = rename[net] = f"{tag}_{net}"
        return r
    for c in nlb.cells:
        lc = lib.cells[c.type]
        counter[0] += 1
        pins = {}
        for p, net in c.pins.items():
            pins[p] = rn(net) if p in lc.input_pins else rename.setdefault(net, f"{tag}_{net}")
        out.cells.append(NCell(f"U{counter[0]}", c.type, pins))
    return {o: rn(nlb.aliases.get(o, o)) for o in nlb.outputs}



# ------------------------------------------------------------------------------------------------------------ cut-point LEC
def cutpoint_lec(aig: Aig, kind, f0, f1, outs, ext: np.ndarray, out: Netlist, gnet: Dict[int, str], lib: Library, blk: np.ndarray,
                 cell_block: List[int], conflict_limit: int = 20000) -> dict:
    """Formal hierarchical cut-point LEC of the stitched netlist against the original graph (no simulation, no global miter).

    Cut points sit on the *block boundaries*: a signal is cut only where it is READ by a different block (or by the top level). Inside a
    block nothing is cut (the mapper may re-derive any internal signal, so cutting there would leave a free variable the netlist cone never
    uses). For every block b, over the same free inputs (`<net>__cut` for signals of other blocks, the PI name for primary inputs):
      A_b: the original nodes of block b (taken from the ORIGINAL graph);
      B_b: the cells of block b taken from the FINAL stitched netlist, every input fed by another block's net rewired to its free input.
    Outputs: one per boundary signal of b. The top level (output inverters, port aliases) gets its own small miter.
    Every A_b == B_b is proven by the C++ SAT-sweeper. The cones of different blocks meet only at cut inputs, so the conjunction of the
    per-block proofs is exactly the global proof: by induction over the acyclic block DAG the stitched netlist computes the original
    primary outputs -- covering every block instance, the renaming, the leaf wiring and the output inversions.
    Identical (A_b, B_b, leaf<->pin correspondence) triples -- repeated module instances -- are proven once."""
    from evohdl.eda.flow import verify as lec
    pis = [nm for nm, _ in aig.inputs]
    pi_set = set(pis)
    ext_vars = np.flatnonzero(ext)
    net_of = {int(v): gnet[int(v)] for v in ext_vars.tolist()}
    bnd = {n for n in net_of.values() if n not in pi_set and n not in (CONST0, CONST1)}
    nb = int(blk.max()) + 1 if (blk >= 0).any() else 0
    ands = np.flatnonzero(kind == native.K_A)
    order = np.argsort(blk[ands], kind="stable"); sa = ands[order]
    bounds = np.searchsorted(blk[sa], np.arange(nb + 1))
    cells_of: List[List[int]] = [[] for _ in range(nb)]
    top_cells: List[int] = []
    for ci, cb in enumerate(cell_block):
        (top_cells if cb < 0 else cells_of[cb]).append(ci)

    def leaf_name(w: int) -> str:
        if w <= len(pis):
            return pis[w - 1]
        n = net_of[w]
        if n in pi_set:
            return n
        if n in (CONST0, CONST1):
            raise native.Unsupported("boundary signal reduced to a constant")
        return n + "__cut"

    proven: Dict[bytes, str] = {}
    stats = {"pairs": 0, "proved_unique": 0, "status": "EQUIVALENT"}

    def prove(A: Aig, B: Netlist, leaf_order, tag):
        h = hashlib.blake2b(digest_size=20)
        h.update(_signature(A))
        canon: Dict[str, int] = {nm: i for i, nm in enumerate(leaf_order)}
        for c in B.cells:
            toks = [c.type]
            for p in sorted(c.pins):
                n = c.pins[p]
                if n not in canon:
                    canon[n] = len(canon)
                toks.append(f"{p}={canon[n]}")
            h.update(("|".join(toks) + ";").encode())
        for k, nm in enumerate(B.outputs):                                     # by position (names carry instance-specific var ids)
            h.update(f"{k}>{canon.get(B.aliases.get(nm, nm), -1)};".encode())
        key = h.digest()
        stats["pairs"] += 1
        if key in proven:
            return proven[key]
        st = lec(A, B.to_aig(lib), conflict_limit).status
        proven[key] = st; stats["proved_unique"] += 1
        if st != "EQUIVALENT":
            stats["status"] = st; stats["failed"] = tag
        return st

    for b in range(nb):
        members = sa[bounds[b]:bounds[b + 1]]
        if not len(members):
            continue
        A, leaves = _extract(kind, f0, f1, members, ext[members], blk, f"b{b}")
        names = [leaf_name(int(w)) for w in leaves.tolist()]
        A.inputs = [(nm, lit) for nm, (_, lit) in zip(names, A.inputs)]
        ev = members[ext[members]].tolist()
        A.outputs = [(f"cp{v}", lit) for v, (_, lit) in zip(ev, A.outputs)]
        own = f"b{b}_"
        B = Netlist(f"cp_b{b}")
        driven = set()
        for ci in cells_of[b]:
            c = out.cells[ci]; lc = lib.cells[c.type]; pins = dict(c.pins)
            for p in lc.input_pins:
                if pins[p] in bnd and not pins[p].startswith(own):
                    pins[p] = pins[p] + "__cut"
            for o in lc.output_pins:
                driven.add(pins[o])
            B.cells.append(NCell(c.name, c.type, pins))
        used = set()
        for c in B.cells:
            for p in lib.cells[c.type].input_pins:
                if c.pins[p] not in driven and c.pins[p] not in (CONST0, CONST1):
                    used.add(c.pins[p])
        B.inputs = sorted(used | set(names))
        B.outputs = [nm for nm, _ in A.outputs]
        for v in ev:
            net = net_of[v]
            B.aliases[f"cp{v}"] = net if (net.startswith(own) or net not in bnd) else net + "__cut"
        if prove(A, B, names, f"block {b}") == "NOT_EQUIVALENT":
            break
    if stats["status"] == "EQUIVALENT":                                         # top level: output inversions / port aliases
        topA = Aig(); top_in: Dict[str, int] = {}
        for (nm, _), l in zip(aig.outputs, outs.tolist()):
            v = int(l) >> 1
            if v == 0:
                base = 0
            else:
                ln = leaf_name(v) if (blk[v] >= 0 or v <= len(pis)) else None
                if ln not in top_in:
                    top_in[ln] = topA.new_input(ln)
                base = top_in[ln]
            topA.add_output(nm, base ^ (int(l) & 1))
        B = Netlist("cp_top")
        for ci in top_cells:
            c = out.cells[ci]; lc = lib.cells[c.type]; pins = dict(c.pins)
            for p in lc.input_pins:
                if pins[p] in bnd:
                    pins[p] += "__cut"
            B.cells.append(NCell(c.name, c.type, pins))
        B.inputs = sorted(top_in)
        B.outputs = [nm for nm, _ in aig.outputs]
        for nm, net in out.aliases.items():
            B.aliases[nm] = net + "__cut" if net in bnd else net
        prove(topA, B, [nm for nm, _ in topA.inputs], "top level")
    return {"status": stats["status"], "cut_points": int(len(ext_vars)), "block_pairs": stats["pairs"], "unique_proofs": stats["proved_unique"],
            "failed": stats.get("failed")}


# ------------------------------------------------------------------------------------------------------------ driver
def run_scale_flow(aig: Aig, lib: Library, name: str = "top", max_block_ands: int = 60000, effort: int = 1, jobs: int = 1,
                   hier: bool = True, dedup: bool = True, verify: str = "blocks", conflict_limit: int = 20000,
                   part: Optional[Dict[int, int]] = None, log=None, _tamper=None) -> dict:
    if aig.latches:
        raise native.Unsupported("run_scale_flow handles combinational designs only (latches: use run_flow)")
    if not native.available():
        raise RuntimeError("run_scale_flow needs the C++ kernel: " + native.last_error())
    from evohdl.eda.flow import verify as lec
    from evohdl.eda.techmap import TechMapper
    log = log or (lambda *_: None)
    T0 = time.time(); stage = {}
    t = time.time()
    nat = native.to_native(aig)
    info, kind, f0, f1, outs, _, _ = native.export_arrays(nat)
    nodes = np.zeros(1, dtype=np.int64)
    packed = native._lib.evo_aig_mem(nat.h, native._ptr(nodes))
    n_ands = int(info["ands"])
    stage["import"] = time.time() - t
    log(f"  imported {n_ands} ANDs; packed AIG {packed / max(1, nodes[0]):.1f} B/node ({packed / 1e6:.1f} MB)")

    t = time.time()
    if part is not None:
        if isinstance(part, np.ndarray):                                   # block id per var (-1 = not an AND), length == number of vars
            blk = np.where(kind == native.K_A, part[: len(kind)], -1).astype(np.int32)
        else:
            blk = np.full(len(kind), -1, dtype=np.int32)
            for v, b in part.items():
                blk[v] = b
        nb = int(blk.max()) + 1
    else:
        blk, nb = make_partition(kind, f0, f1, nat, max_block_ands, hier, log)
    stage["partition"] = time.time() - t
    ands = np.flatnonzero(kind == native.K_A)
    # nodes needed outside their block
    ext = np.zeros(len(kind), bool)
    a_all = (f0[ands] >> 1).astype(np.int64); b_all = (f1[ands] >> 1).astype(np.int64)
    for fan in (a_all, b_all):
        cross = (blk[fan] >= 0) & (blk[fan] != blk[ands])
        ext[fan[cross]] = True
    for l in outs.tolist():
        v = int(l) >> 1
        if blk[v] >= 0:
            ext[v] = True
    cut_nets = int(ext.sum())

    t = time.time()
    blocks: List[Aig] = []; leaves_of: List[np.ndarray] = []; outs_of: List[np.ndarray] = []; sig_index: Dict[bytes, int] = {}
    rep_of: List[int] = []
    blk_orig: List[int] = []                           # original (possibly sparse) block id of every non-empty block
    order = np.argsort(blk[ands], kind="stable")
    sorted_ands = ands[order]
    bounds = np.searchsorted(blk[sorted_ands], np.arange(nb + 1))
    for b in range(nb):
        members = sorted_ands[bounds[b]:bounds[b + 1]]
        if not len(members):
            continue
        g, leaves = _extract(kind, f0, f1, members, ext[members], blk, f"b{b}")
        sig = _signature(g)
        rep = sig_index.get(sig) if dedup else None
        if rep is None:
            rep = len(blocks); blocks.append(g)
            if dedup:
                sig_index[sig] = rep
        else:
            blocks_dup = True
        leaves_of.append(leaves); outs_of.append(members[ext[members]]); rep_of.append(rep); blk_orig.append(b)
    uniq = len(blocks); total_blocks = len(rep_of)
    stage["extract"] = time.time() - t
    log(f"  {total_blocks} blocks -> {uniq} unique after dedup (cut nets {cut_nets})")

    t = time.time()
    _JOB.update(blocks=blocks, lib=lib, effort=effort, verify=(verify in ("blocks", "both", "cutpoint", "formal")), conflict_limit=conflict_limit)
    results = {}
    if jobs > 1 and uniq > 1 and "fork" not in mp.get_all_start_methods():
        log("  (no fork() on this platform: running blocks serially; use WSL for --jobs > 1)")
        jobs = 1
    if jobs > 1 and uniq > 1:
        ctx = mp.get_context("fork")
        with ctx.Pool(min(jobs, uniq)) as pool:
            for i, nl, st, na, dt in pool.imap_unordered(_work, range(uniq)):
                results[i] = (nl, st, na, dt)
    else:
        for i in range(uniq):
            _, nl, st, na, dt = _work(i)
            results[i] = (nl, st, na, dt)
    stage["optimize+map+blockLEC"] = time.time() - t
    block_status = [results[i][1] for i in range(uniq)]

    t = time.time()
    tm = TechMapper(lib, "area")
    inv = tm.inv
    out = Netlist(name)
    out.inputs = [nm for nm, _ in aig.inputs]
    out.outputs = [nm for nm, _ in aig.outputs]
    gnet: Dict[int, str] = {1 + i: nm for i, (nm, _) in enumerate(aig.inputs)}
    counter = [0]
    cell_block: List[int] = []
    for bi in range(total_blocks):
        nlb = results[rep_of[bi]][0]
        leaf_nets = [gnet[int(v)] for v in leaves_of[bi].tolist()]
        n0 = len(out.cells)
        mapping = _instantiate(out, nlb, f"b{blk_orig[bi]}", leaf_nets, lib, counter)
        cell_block.extend([blk_orig[bi]] * (len(out.cells) - n0))
        for j, v in enumerate(outs_of[bi].tolist()):
            gnet[int(v)] = mapping[f"o{j}"]
    inv_net: Dict[str, str] = {}
    for (nm, _), l in zip(aig.outputs, outs.tolist()):
        v, c = int(l) >> 1, int(l) & 1
        if v == 0:
            out.aliases[nm] = CONST1 if c else CONST0
            continue
        net = gnet[v]
        if c:
            if net not in inv_net:
                counter[0] += 1
                o = f"inv_{len(inv_net)}"
                out.cells.append(NCell(f"U{counter[0]}", inv.name, {inv.input_pins[0]: net, inv.output_pins[0]: o})); cell_block.append(-1)
                inv_net[net] = o
            net = inv_net[net]
        out.aliases[nm] = net
    stage["stitch"] = time.time() - t
    if _tamper is not None:
        _tamper(out)                                   # test hook: corrupt the stitched netlist to prove the checker catches it

    status = "EQUIVALENT" if all(s == "EQUIVALENT" for s in block_status) else ("NOT_VERIFIED" if verify == "none" else "CHECK_BLOCKS")
    if verify == "none":
        status = "SKIPPED"
    stitch = None
    cp = None
    if verify in ("cutpoint", "formal"):
        t = time.time()
        cp = cutpoint_lec(aig, kind, f0, f1, outs, ext, out, gnet, lib, blk, cell_block, conflict_limit)
        stage["cutpoint_lec"] = time.time() - t
        stitch = "FORMAL_" + cp["status"]
        if cp["status"] == "NOT_EQUIVALENT":
            status = "NOT_EQUIVALENT"
    elif verify != "none":
        # blocks are proven one by one; this catches any wiring/renaming mistake in the stitching itself (random simulation of the
        # complete stitched netlist against the original graph; a mismatch is a real counter-example, a pass is evidence not proof)
        from evohdl.eda.flow import sim_check
        t = time.time()
        r = sim_check(aig, out.to_aig(lib), nbits=512)
        stitch = r.status
        stage["stitch_sim"] = time.time() - t
        if r.status == "NOT_EQUIVALENT":
            status = "NOT_EQUIVALENT"
    glob = None
    if verify in ("global", "both"):
        t = time.time()
        glob = lec(aig, out.to_aig(lib), conflict_limit).status
        stage["global_lec"] = time.time() - t
    area = out.area(lib)
    del _JOB["blocks"]
    return {
        "netlist": out, "area": area, "cells": len(out.cells), "ands": n_ands, "blocks": total_blocks, "unique_blocks": uniq,
        "dedup_saved_blocks": total_blocks - uniq, "unique_netlists": [results[i][0] for i in range(uniq)], "block_rep": rep_of,
        "unique_block_status": block_status, "block_ids": [int(b) for b in np.unique(blk[ands]).tolist()] if len(ands) < 5_000_000 else [], "cut_nets": cut_nets, "block_lec": status, "stitch_sim": stitch, "cutpoint": cp, "global_lec": glob,
        "verified": glob or status, "bytes_per_node": packed / max(1, nodes[0]), "peak_rss_mb": _rss_mb(),
        "stage_seconds": {k: round(v, 2) for k, v in stage.items()}, "seconds": time.time() - T0, "jobs": jobs,
    }
