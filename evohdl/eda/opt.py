"""
opt.py -- AIG optimization: cut-based rewriting (functional hashing with Shannon resynthesis), tree balancing and
SAT-based functional reduction (fraig-lite). Every pass returns a NEW functionally-equivalent AIG; the test-suite
proves that with the in-house CEC on every benchmark, and optimize() additionally refuses to return a result that is
larger than its input.

rewrite : for each node enumerate <=4-input cuts, resynthesize each cut function by Shannon decomposition into the new
          graph, and keep whichever implementation adds the fewest NEW nodes (structural hashing makes identical
          sub-functions share). Never trusts a heuristic gain: the baseline copy is always a candidate.
balance : re-associate AND trees by level (depth reduction, area-neutral).
fraig   : random-simulation signatures + SAT proof (cec.py) to merge functionally equivalent nodes.
"""
from __future__ import annotations

from collections import Counter
import functools
import random
from typing import Dict, List, Tuple

from evohdl.eda.aig import Aig, FALSE, TRUE
from evohdl.eda.sat import Solver
from evohdl.eda.cec import aig_to_cnf
from evohdl.eda.techmap import NV, VP

K_CUT = 4


# ---------------------------------------------------------------------------- helpers
def _copy_interface(old: Aig, new: Aig) -> Dict[int, int]:
    m = {0: 0}
    for name, lit in old.inputs:
        m[lit >> 1] = new.new_input(name)
    for l in old.latches:
        m[l["q"] >> 1] = new.new_latch(l["name"], l["init"])
    return m


def _finish(old: Aig, new: Aig, m: Dict[int, int]) -> Aig:
    tr = lambda l: m[l >> 1] ^ (l & 1)
    for name, lit in old.outputs:
        new.add_output(name, tr(lit))
    for lo, ln in zip(old.latches, new.latches):
        ln["next"] = tr(lo["next"]) if lo["next"] is not None else None
    return new.cleanup()


def share_mux_decoders(old: Aig) -> Aig:
    """Factor common select decoding out of banks of complete mux trees."""
    muxes: dict[int, tuple[int, int]] = {}
    selectors: dict[int, tuple[int, ...]] = {}
    for v in old._reachable():
        if old.kind[v] != "a":
            continue
        left, right = old.f0[v], old.f1[v]
        if not (left & right & 1) or old.kind[left >> 1] != "a" or old.kind[right >> 1] != "a":
            continue
        a, b = old.f0[left >> 1], old.f1[left >> 1]
        c, d = old.f0[right >> 1], old.f1[right >> 1]
        for s, data in ((a, b), (b, a)):
            for t, other in ((c, d), (d, c)):
                if s != t ^ 1:
                    continue
                children = selectors.get(data >> 1, ())
                select = s >> 1
                axes = (select,)
                if children == selectors.get(other >> 1, ()) and select not in children and len(children) < 6:
                    axes += children
                if len(axes) > len(selectors.get(v, ())):
                    selectors[v] = axes
                    # The positive AIG literal represents the complemented mux output.
                    muxes[v] = (data ^ 1, other ^ 1) if s & 1 else (other ^ 1, data ^ 1)

    counts = Counter(selectors.values())
    roots = {}
    absorbed = set()

    def leaves(lit, depth):
        if depth == 0:
            return [lit]
        node, phase = lit >> 1, lit & 1
        absorbed.add(node)
        low, high = muxes[node]
        return leaves(low ^ phase, depth - 1) + leaves(high ^ phase, depth - 1)

    # A parent tree can absorb matching child muxes. Rebuild child nodes normally
    # so their other consumers still receive the original function.
    for v, axes in reversed(selectors.items()):
        if v not in absorbed and len(axes) >= 3 and counts[axes] >= 8:
            roots[v] = leaves(v * 2, len(axes))
    if not roots:
        return old

    new = Aig()
    mapped = _copy_interface(old, new)
    decoders = {}

    def translate(lit):
        return mapped[lit >> 1] ^ (lit & 1)

    for v in old._reachable():
        if v in roots:
            axes = selectors[v]
            if axes not in decoders:
                terms = [TRUE]
                for select in axes:
                    s = mapped[select]
                    terms = [new.AND(term, choice) for term in terms for choice in (s ^ 1, s)]
                decoders[axes] = terms
            mapped[v] = new.OR_many([new.AND(term, translate(data))
                                     for term, data in zip(decoders[axes], roots[v], strict=True)])
        elif old.kind[v] == "a":
            mapped[v] = new.AND(translate(old.f0[v]), translate(old.f1[v]))
    return _finish(old, new, mapped)


# ---------------------------------------------------------------------------- cuts + truth tables
def enumerate_cuts(aig: Aig, k: int = K_CUT, max_cuts: int = 8) -> Dict[int, List[Tuple[int, ...]]]:
    cuts: Dict[int, List[Tuple[int, ...]]] = {0: [()]}
    for v in range(1, aig.size):
        if aig.kind[v] != "a":
            cuts[v] = [(v,)]
            continue
        a, b = aig.f0[v] >> 1, aig.f1[v] >> 1
        found = {(v,)}
        for ca in cuts[a]:
            for cb in cuts[b]:
                u = tuple(sorted(set(ca) | set(cb)))
                if len(u) <= k:
                    found.add(u)
        lst = sorted(found, key=lambda c: (len(c), c))
        keep: List[Tuple[int, ...]] = []
        ksets: List[frozenset] = []
        ksigs: List[int] = []
        for c in lst:                                   # drop dominated (superset) cuts; 64-bit signature pre-filter
            sig = 0
            for x in c:
                sig |= 1 << (x & 63)
            fs = frozenset(c)
            for fo, so in zip(ksets, ksigs):
                if not (so & ~sig) and fo <= fs:
                    break
            else:
                keep.append(c)
                ksets.append(fs)
                ksigs.append(sig)
        cuts[v] = keep[:max_cuts]
    return cuts


def cone_tt(aig: Aig, v: int, leaves: Tuple[int, ...]) -> int:
    from evohdl.eda.techmap import cone_tt as _fast
    return _fast(aig, v, tuple(leaves))


@functools.lru_cache(maxsize=1 << 20)
def _cofactor(tt: int, m: int, i: int, val: int) -> int:
    """Cofactor of tt w.r.t. variable i (result still an m-variable table, independent of i). Bit-parallel, memoized."""
    sh = 1 << i
    if val:
        x = tt & VP[m][i]
        return x | (x >> sh)
    x = tt & NV[m][i]
    return x | (x << sh)


@functools.lru_cache(maxsize=1 << 19)
def _support(tt: int, m: int) -> Tuple[int, ...]:
    return tuple(i for i in range(m) if _cofactor(tt, m, i, 0) != _cofactor(tt, m, i, 1))


_ISOP_CACHE: Dict[Tuple[int, int, int], Tuple[tuple, int]] = {}


def _isop(L: int, U: int, m: int, cache=None) -> Tuple[tuple, int]:
    """Minato-Morreale irredundant SOP for any function between L (on-set) and U (upper bound).
    Returns (cubes as ((pos_mask, neg_mask), ...), truth table of the cover). Memoized globally."""
    full = (1 << (1 << m)) - 1
    if L == 0:
        return (), 0
    if U == full:
        return ((0, 0),), full
    key = (L, U, m)
    r = _ISOP_CACHE.get(key)
    if r is not None:
        return r
    i = next(j for j in range(m - 1, -1, -1)
             if _cofactor(L, m, j, 0) != _cofactor(L, m, j, 1) or _cofactor(U, m, j, 0) != _cofactor(U, m, j, 1))
    L0, L1 = _cofactor(L, m, i, 0), _cofactor(L, m, i, 1)
    U0, U1 = _cofactor(U, m, i, 0), _cofactor(U, m, i, 1)
    c0, f0 = _isop(L0 & ~U1 & full, U0, m)
    c1, f1 = _isop(L1 & ~U0 & full, U1, m)
    c2, f2 = _isop(((L0 & ~f0) | (L1 & ~f1)) & full, U0 & U1, m)
    cubes = tuple((p, n | (1 << i)) for p, n in c0) + tuple((p | (1 << i), n) for p, n in c1) + tuple(c2)
    cover = ((f0 & ~VP[m][i]) | (f1 & VP[m][i]) | f2) & full
    if len(_ISOP_CACHE) > 600000:
        _ISOP_CACHE.clear()
    _ISOP_CACHE[key] = r = (cubes, cover)
    return r


# ---- recipes: structure of an implementation as a small expression tree over leaf indices (built once per function,
#      evaluated against any set of leaf literals)
def _eval_tree(g: Aig, t: tuple, leaves: List[int]) -> int:
    k = t[0]
    if k == "l":
        return leaves[t[1]] ^ t[2]
    if k == "c":
        return TRUE if t[1] else FALSE
    if k == "and":
        return g.AND(_eval_tree(g, t[1], leaves), _eval_tree(g, t[2], leaves))
    if k == "or":
        return g.OR(_eval_tree(g, t[1], leaves), _eval_tree(g, t[2], leaves))
    if k == "xor":
        return g.XOR(_eval_tree(g, t[1], leaves), _eval_tree(g, t[2], leaves))
    if k == "mux":
        a = _eval_tree(g, t[2], leaves)
        b = _eval_tree(g, t[3], leaves)
        return g.MUX(leaves[t[1]], a, b)
    if k == "andm":
        return g.AND_many([_eval_tree(g, x, leaves) for x in t[1]])
    return g.OR_many([_eval_tree(g, x, leaves) for x in t[1]])          # "orm"


@functools.lru_cache(maxsize=1 << 18)
def _factor_tree(cubes: tuple, m: int) -> tuple:
    """Algebraic factoring (most-frequent-literal division) of an SOP into a recipe tree."""
    if not cubes:
        return ("c", 0)
    if any(p == 0 and n == 0 for p, n in cubes):
        return ("c", 1)
    if len(cubes) == 1:
        p, n = cubes[0]
        lits = [("l", i, 0) for i in range(m) if (p >> i) & 1] + [("l", i, 1) for i in range(m) if (n >> i) & 1]
        return lits[0] if len(lits) == 1 else ("andm", tuple(lits))
    cnt: Dict[Tuple[int, int], int] = {}
    for p, n in cubes:
        for i in range(m):
            if (p >> i) & 1:
                cnt[(i, 0)] = cnt.get((i, 0), 0) + 1
            if (n >> i) & 1:
                cnt[(i, 1)] = cnt.get((i, 1), 0) + 1
    (i, pol), c = max(cnt.items(), key=lambda kv: (kv[1], -kv[0][0], kv[0][1])) if cnt else ((0, 0), 0)
    if c < 2:
        return ("orm", tuple(_factor_tree((cu,), m) for cu in cubes))
    bit = 1 << i
    with_l, without = [], []
    for p, n in cubes:
        if pol == 0 and p & bit:
            with_l.append((p & ~bit, n))
        elif pol == 1 and n & bit:
            with_l.append((p, n & ~bit))
        else:
            without.append((p, n))
    return ("or", ("and", ("l", i, pol), _factor_tree(tuple(with_l), m)), _factor_tree(tuple(without), m))


@functools.lru_cache(maxsize=1 << 18)
def _shannon_tree(tt: int, m: int, top: int) -> tuple:
    full = (1 << (1 << m)) - 1
    if tt == 0:
        return ("c", 0)
    if tt == full:
        return ("c", 1)
    support = _support(tt, m)
    i = top if top in support else support[0]
    f0, f1 = _cofactor(tt, m, i, 0), _cofactor(tt, m, i, 1)
    x, nx = ("l", i, 0), ("l", i, 1)
    if f1 == (f0 ^ full):
        return ("xor", x, _shannon_tree(f0, m, -1))
    if f0 == 0:
        return ("and", x, _shannon_tree(f1, m, -1))
    if f1 == 0:
        return ("and", nx, _shannon_tree(f0, m, -1))
    if f0 == full:
        return ("or", nx, _shannon_tree(f1, m, -1))
    if f1 == full:
        return ("or", x, _shannon_tree(f0, m, -1))
    return ("mux", i, _shannon_tree(f1, m, -1), _shannon_tree(f0, m, -1))


def _build_cover(g: Aig, cubes, leaves: List[int]) -> int:
    return _eval_tree(g, _factor_tree(tuple(cubes), len(leaves)), leaves)


def _build_tt(g: Aig, tt: int, m: int, leaves: List[int], top: int = -1) -> int:
    return _eval_tree(g, _shannon_tree(tt, m, top), leaves)


def _best_build(g: Aig, tt: int, m: int, leaves: List[int]) -> Tuple[int, int]:
    """Try each support variable as the top split; return (cost_in_new_nodes, top_var) of the cheapest."""
    full = (1 << (1 << m)) - 1
    if tt in (0, full):
        return 0, -1
    support = [i for i in range(m) if _cofactor(tt, m, i, 0) != _cofactor(tt, m, i, 1)]
    best = (10 ** 9, support[0])
    for top in support:
        mark = g.checkpoint()
        _build_tt(g, tt, m, leaves, top)
        cost = g.checkpoint() - mark
        g.rollback(mark)
        if cost < best[0]:
            best = (cost, top)
    return best


# ---------------------------------------------------------------------------- passes
def _mffc(old: Aig, v: int, leafset, fan) -> Tuple[int, set]:
    """Maximum fanout-free cone of v w.r.t. the cut: (size incl. v, old nodes that die other than v)."""
    cnt: Dict[int, int] = {}
    dead = set()
    stack = [v]
    while stack:
        x = stack.pop()
        for lit in (old.f0[x], old.f1[x]):
            f = lit >> 1
            if f in leafset or old.kind[f] != "a":
                continue
            c = cnt.get(f, fan[f]) - 1
            cnt[f] = c
            if c == 0:
                dead.add(f)
                stack.append(f)
    return 1 + len(dead), dead


def _alive(new: Aig, lit: int, mark: int, images: set) -> int:
    """How many images of to-be-replaced old nodes stay alive because the candidate structure reuses them."""
    seen = set()
    stack = [lit >> 1]
    while stack:
        w = stack.pop()
        if w in seen or new.kind[w] != "a":
            continue
        if w >= mark:
            seen.add(w)
            stack.append(new.f0[w] >> 1)
            stack.append(new.f1[w] >> 1)
        elif w in images:
            seen.add(w)
            stack.append(new.f0[w] >> 1)
            stack.append(new.f1[w] >> 1)
    return sum(1 for w in seen if w < mark)


def _candidates(g: Aig, tt: int, m: int, leaves: List[int], shannon: bool):
    """Closures that build tt over `leaves` in g: Shannon splits on each support var, ISOP-factored on/off set."""
    full = (1 << (1 << m)) - 1
    if tt in (0, full):
        yield (lambda: FALSE if tt == 0 else TRUE)
        return
    support = _support(tt, m)
    if shannon:
        for top in support:
            yield (lambda top=top: _build_tt(g, tt, m, leaves, top))
    on, _ = _isop(tt, tt, m)
    yield (lambda: _build_cover(g, on, leaves))
    off, _ = _isop(tt ^ full, tt ^ full, m)
    yield (lambda: _build_cover(g, off, leaves) ^ 1)


def rewrite(old: Aig, k: int = K_CUT, max_cuts: int = 8, shannon: bool = True, zero_gain: bool = False) -> Aig:
    """DAG-aware rewriting. For every node and cut the candidate implementations are costed as
       live_nodes = (new nodes created) + (old cone nodes the candidate still reuses)
    against the size S of the node's maximum fanout-free cone; the best strictly-smaller candidate wins."""
    new = Aig()
    m = _copy_interface(old, new)
    cuts = enumerate_cuts(old, k, max_cuts)
    fan = [0] * old.size
    for v in range(1, old.size):
        if old.kind[v] == "a":
            fan[old.f0[v] >> 1] += 1
            fan[old.f1[v] >> 1] += 1
    for l in old._roots():
        fan[l >> 1] += 1
    for v in range(1, old.size):
        if old.kind[v] != "a":
            continue
        a, b = old.f0[v], old.f1[v]
        la, lb = m[a >> 1] ^ (a & 1), m[b >> 1] ^ (b & 1)
        best = None                                   # (gain, -cost, tt, cut, leaves, which)
        for cut in cuts[v]:
            if len(cut) < 2 or v in cut:
                continue
            S, dead = _mffc(old, v, set(cut), fan)
            if S <= 1:                                   # only v itself would die: nothing to gain from re-synthesis
                continue
            tt = cone_tt(old, v, cut)
            leaves = [m[x] for x in cut]
            images = {m[x] >> 1 for x in dead}
            for ci, builder in enumerate(_candidates(new, tt, len(cut), leaves, shannon)):
                mark = new.checkpoint()
                lit = builder()
                cost = new.checkpoint() - mark
                alive = _alive(new, lit, mark, images) if cost < S else S
                new.rollback(mark)
                gain = S - (alive + cost)
                if (gain > 0 or (zero_gain and gain == 0 and cost > 0)) and (best is None or (gain, -cost) > (best[0], best[1])):
                    best = (gain, -cost, tt, cut, leaves, ci)
        if best is None:
            m[v] = new.AND(la, lb)
        else:
            _, _, tt, cut, leaves, ci = best
            for cj, builder in enumerate(_candidates(new, tt, len(cut), leaves, shannon)):
                if cj == ci:
                    m[v] = builder()
                    break
    return _finish(old, new, m)


# ---------------------------------------------------------------------------- resubstitution
def _var_pat(i: int, m: int) -> int:
    """Truth-table pattern of variable i over m variables (any m), built by repunit multiplication."""
    nb = 1 << m
    block = ((1 << (1 << i)) - 1) << (1 << i)
    period = 2 << i
    return block * (((1 << nb) - 1) // ((1 << period) - 1))


def _rd_cut(old: Aig, v: int, K: int):
    """Reconvergence-driven cut of v with <= K leaves; returns (leaves set, cone nodes list incl. v)."""
    leaves = {v}
    cone = []
    while True:
        best, best_cost = None, 10 ** 9
        for x in leaves:
            if old.kind[x] != "a":
                continue
            a, b = old.f0[x] >> 1, old.f1[x] >> 1
            cost = (a not in leaves) + (b not in leaves) - 1
            if cost < best_cost or (cost == best_cost and best is not None and x > best):
                best, best_cost = x, cost
        if best is None or len(leaves) + best_cost > K:
            break
        leaves.discard(best)
        cone.append(best)
        leaves.add(old.f0[best] >> 1)
        leaves.add(old.f1[best] >> 1)
    return leaves, cone


def resub(old: Aig, K: int = 8, max_div: int = 48, zero_resub_only: bool = False) -> Aig:
    """Window-based resubstitution (ABC `resub`): re-express a node with <= 2 new AND gates over divisors that already
    exist (inside its reconvergence-driven window, or hanging off it). Gain = |MFFC(v)| - new nodes; only strictly
    positive gains are taken. Divisors exclude the node's own MFFC, so no accounting overlap is possible."""
    new = Aig()
    m = _copy_interface(old, new)
    fan = [0] * old.size
    fo: Dict[int, List[int]] = {}
    for v in range(1, old.size):
        if old.kind[v] == "a":
            for f in (old.f0[v] >> 1, old.f1[v] >> 1):
                fan[f] += 1
                fo.setdefault(f, []).append(v)
    for l in old._roots():
        fan[l >> 1] += 1
    level = old.levels()
    for v in range(1, old.size):
        if old.kind[v] != "a":
            continue
        a, b = old.f0[v], old.f1[v]
        la, lb = m[a >> 1] ^ (a & 1), m[b >> 1] ^ (b & 1)
        done = False
        leaves, cone = _rd_cut(old, v, K)
        if len(cone) >= 2:
            S, dead = _mffc(old, v, leaves, fan)
            if S >= 2:
                ll = sorted(leaves)
                nv = len(ll)
                full = (1 << (1 << nv)) - 1
                pat = {x: _var_pat(i, nv) for i, x in enumerate(ll)}
                pat[0] = 0
                cone_set = set(cone)
                # truth tables of every cone node (cone is in expansion order: parents before children -> evaluate reversed)
                def tt_of(x):
                    r = pat.get(x)
                    if r is not None:
                        return r
                    fa, fb = old.f0[x], old.f1[x]
                    r = (tt_of(fa >> 1) ^ (full if fa & 1 else 0)) & (tt_of(fb >> 1) ^ (full if fb & 1 else 0))
                    pat[x] = r
                    return r
                tv = tt_of(v)
                divs = [x for x in list(leaves) + cone if x != v and x not in dead]
                dset = set(divs) | {v}
                # expanded divisors: nodes outside the window whose fanins are both available divisors
                frontier = list(divs)
                for x in frontier:
                    for y in fo.get(x, ()):
                        if y in dset or y in dead or y >= v or len(divs) >= max_div * 2:     # y < v: already mapped
                            continue
                        if (old.f0[y] >> 1) in dset and (old.f1[y] >> 1) in dset and y != v:
                            divs.append(y)
                            dset.add(y)
                            tt_of(y)
                divs = sorted(divs, key=lambda x: -level[x])[:max_div]
                dt = [(x, tt_of(x)) for x in divs]
                # literal-level divisor list: (var, phase, table)
                lits = []
                for x, t in dt:
                    lits.append((x, 0, t))
                    lits.append((x, 1, t ^ full))
                best = None            # (gain, cost, kind, payload)

                def consider(cost, kind, payload):
                    nonlocal best
                    gain = S - cost
                    if gain > 0 and (best is None or (gain, -cost) > (best[0], -best[1])):
                        best = (gain, cost, kind, payload)

                for target, flip in ((tv, 0), (tv ^ full, 1)):
                    # 0-resub
                    for x, ph, t in lits:
                        if t == target:
                            consider(0, "wire", (x, ph, flip))
                    if zero_resub_only:
                        continue
                    cover = [(x, ph, t) for x, ph, t in lits if target & ~t == 0]     # t >= target
                    # 1-resub: target = t1 & t2
                    for i in range(len(cover)):
                        for j in range(i + 1, len(cover)):
                            if cover[i][2] & cover[j][2] == target and cover[i][0] != cover[j][0]:
                                consider(1, "and", (cover[i][:2], cover[j][:2], flip))
                    # 2-resub: target = t1 & (t2 | t3)
                    for x1, p1, t1 in cover:
                        care = t1
                        xs = [(x, ph, t) for x, ph, t in lits if t & care & ~target == 0 and x != x1]
                        for i in range(len(xs)):
                            for j in range(i + 1, len(xs)):
                                if xs[i][0] != xs[j][0] and (xs[i][2] | xs[j][2]) & care == target & care and \
                                        (xs[i][2] | xs[j][2]) & t1 & target == target:
                                    consider(2, "andor", ((x1, p1), xs[i][:2], xs[j][:2], flip))
                if best is not None:
                    gain, cost, kind, pl = best
                    img = lambda x, ph: m[x] ^ ph
                    if kind == "wire":
                        x, ph, flip = pl
                        m[v] = img(x, ph) ^ flip
                    elif kind == "and":
                        (x1, p1), (x2, p2), flip = pl
                        m[v] = new.AND(img(x1, p1), img(x2, p2)) ^ flip
                    else:
                        (x1, p1), (x2, p2), (x3, p3), flip = pl
                        m[v] = new.AND(img(x1, p1), new.OR(img(x2, p2), img(x3, p3))) ^ flip
                    done = True
        if not done:
            m[v] = new.AND(la, lb)
    return _finish(old, new, m)


def balance(old: Aig) -> Aig:
    fan = [0] * old.size
    for v in range(1, old.size):
        if old.kind[v] == "a":
            fan[old.f0[v] >> 1] += 1
            fan[old.f1[v] >> 1] += 1
    for l in old._roots():
        fan[l >> 1] += 1
    new = Aig()
    m = _copy_interface(old, new)
    lv: Dict[int, int] = {}

    def level(lit: int) -> int:
        v = lit >> 1
        if v >= len(lv_arr):
            lv_arr.extend([0] * (new.size - len(lv_arr) + 8))
        return lv_arr[v]

    lv_arr: List[int] = [0] * 64

    def new_and(x: int, y: int) -> int:
        r = new.AND(x, y)
        if r >> 1 >= len(lv_arr):
            lv_arr.extend([0] * (new.size - len(lv_arr) + 8))
        if new.kind[r >> 1] == "a":
            lv_arr[r >> 1] = 1 + max(level(x), level(y))
        return r

    def collect(lit: int, out: List[int], root: bool):
        v = lit >> 1
        if not (lit & 1) and old.kind[v] == "a" and (root or fan[v] == 1):
            collect(old.f0[v], out, False)
            collect(old.f1[v], out, False)
        else:
            out.append(lit)

    for v in range(1, old.size):
        if old.kind[v] != "a":
            continue
        leaves: List[int] = []
        collect(v << 1, leaves, True)
        mapped = [m[x >> 1] ^ (x & 1) for x in leaves]
        mapped = sorted(set(mapped), key=lambda l: level(l))
        if any((l ^ 1) in mapped for l in mapped):
            m[v] = FALSE
            continue
        while len(mapped) > 1:
            a, b = mapped[0], mapped[1]
            r = new_and(a, b)
            mapped = sorted(mapped[2:] + [r], key=lambda l: level(l))
        m[v] = mapped[0] if mapped else TRUE
    return _finish(old, new, m)


def _fraig_legacy(old: Aig, nsim: int = 256, conflict_limit: int = 400, max_checks: int = 4000, seed: int = 1) -> Aig:
    """Merge functionally equivalent (up to complement) nodes proven by SAT."""
    rng = random.Random(seed)
    work = Aig.cleanup(old)                    # private copy we may extend/rollback
    mask = (1 << nsim) - 1
    ins = {n: rng.getrandbits(nsim) for n, _ in work.inputs}
    st = {l["name"]: rng.getrandbits(nsim) for l in work.latches}
    _, _, vals = work.simulate(ins, st, nsim)
    reps: Dict[int, List[int]] = {}
    repl: Dict[int, int] = {}                  # var -> literal it is equivalent to (lower var)
    checks = 0
    for v in range(1, work.size):
        if work.kind[v] != "a":
            if work.kind[v] in "il":
                reps.setdefault(vals[v] if not (vals[v] & 1) else vals[v] ^ mask, []).append(v << 1)
            continue
        sig = vals[v]
        key = sig if not (sig & 1) else sig ^ mask
        cands = reps.setdefault(key, [])
        if key == 0 and not any(c == 0 for c in cands):
            cands.append(FALSE)                                  # constant class
        merged = False
        for rl in cands:
            if checks >= max_checks:
                break
            rv = rl >> 1
            phase = (vals[v] != (vals[rv] ^ (mask if rl & 1 else 0))) if rv else (vals[v] != 0)
            target = (rl ^ 1) if (rv and phase) else (rl if rv else (TRUE if phase else FALSE))
            mark = work.checkpoint()
            d = work.XOR(v << 1, repl_lit(target, repl))
            ok = False
            if d == FALSE:
                ok = True
            elif d != TRUE:
                clauses, var_of, n, lit = aig_to_cnf(work, [d])
                s = Solver(n)
                for c in clauses:
                    s.add_clause(c)
                s.add_clause([lit(d)])
                checks += 1
                ok = s.solve(conflict_limit) == "UNSAT"
            work.rollback(mark)
            if ok:
                repl[v] = repl_lit(target, repl)
                merged = True
                break
        if not merged:
            cands.append(v << 1)
    new = Aig()
    m = _copy_interface(work, new)
    for v in range(1, work.size):
        if work.kind[v] == "a":
            if v in repl:
                r = repl[v]
                m[v] = m[r >> 1] ^ (r & 1)
            else:
                a, b = work.f0[v], work.f1[v]
                m[v] = new.AND(m[a >> 1] ^ (a & 1), m[b >> 1] ^ (b & 1))
    return _finish(work, new, m)


def repl_lit(lit: int, repl: Dict[int, int]) -> int:
    while (lit >> 1) in repl:
        r = repl[lit >> 1]
        lit = r ^ (lit & 1)
    return lit


def restyle_xor(old: Aig) -> Aig:
    """Toggle the AIG form of every XOR/XNOR gate between  ~(a&b)&(a|b)  and  (a&~b)|(~a&b)  (same function, same gate
    count, different shared sub-nodes). Adders/counters share nodes better in the first form, comparators in the second;
    used to create an alternative starting structure for the multi-start flow."""
    new = Aig()
    m = _copy_interface(old, new)
    for v in range(1, old.size):
        if old.kind[v] != "a":
            continue
        a, b = old.f0[v], old.f1[v]
        la, lb = m[a >> 1] ^ (a & 1), m[b >> 1] ^ (b & 1)
        if (a & 1) and (b & 1) and old.kind[a >> 1] == "a" and old.kind[b >> 1] == "a":
            x, y = a >> 1, b >> 1
            l1, l2 = old.f0[x], old.f1[x]
            if {old.f0[y], old.f1[y]} == {l1 ^ 1, l2 ^ 1} and (l1 >> 1) != (l2 >> 1):
                i1, i2 = m[l1 >> 1] ^ (l1 & 1), m[l2 >> 1] ^ (l2 & 1)         # r = XOR(l1, l2) = ~XOR(l1, ~l2)
                m[v] = new.AND(new.AND(i1, i2 ^ 1) ^ 1, new.AND(i1 ^ 1, i2) ^ 1) ^ 1
                continue
        m[v] = new.AND(la, lb)
    return _finish(old, new, m)


def fraig(old: Aig, *args, **kwargs) -> Aig:
    """Functional reduction: merge SAT-proven equivalent nodes. Combinational designs use the windowed sweeping engine
    (choices.build_choice_network with a single variant: same merges as the legacy pass, ~10x cheaper); designs with
    registers fall back to the legacy full-cone implementation."""
    if old.latches:
        return _fraig_legacy(old, *args, **kwargs)
    from evohdl.eda.choices import build_choice_network
    net, _members, _stats = build_choice_network([old.cleanup()])
    out = net.cleanup()
    return out if out.num_ands() <= old.num_ands() else old


def optimize(aig: Aig, effort: int = 2, rounds: int = 3, log=None, min_gain: float = 0.003) -> Aig:
    """effort 1: rewrite/refactor/resub/balance/fraig rounds; effort 2 (default): ABC resyn2-style script with zero-gain
    moves + resubstitution + SAT sweeping, repeated while it improves. Never returns a larger graph than the input."""
    from evohdl.eda import native
    if native.available():                     # C++ kernel (same algorithms, ~20-100x faster); EVOHDL_NATIVE=0 forces this Python path
        return native.optimize(aig, effort, rounds, min_gain)
    best = aig.cleanup()
    cur = best
    rw = rewrite
    rwz = lambda g: rewrite(g, 4, 8, True, True)
    rf = lambda g: rewrite(g, k=6, max_cuts=5, shannon=False)
    rfz = lambda g: rewrite(g, k=6, max_cuts=5, shannon=False, zero_gain=True)
    if effort >= 2:
        script = [("balance", balance), ("rewrite", rw), ("refactor6", rf), ("resub", resub), ("balance", balance),
                  ("rewrite", rw), ("rewrite-z", rwz), ("balance", balance), ("refactor6-z", rfz), ("rewrite-z", rwz),
                  ("resub", resub), ("balance", balance), ("fraig", fraig)]
    else:
        script = [("rewrite", rw), ("refactor6", rf), ("resub", resub), ("balance", balance), ("fraig", fraig)]
    for r in range(rounds):
        prev = (cur.num_ands(), cur.depth())
        for name, fn in script:
            cur = fn(cur)
            if log:
                log(f"round {r + 1} {name}: ands={cur.num_ands()} depth={cur.depth()}")
            if cur.num_ands() < best.num_ands() or (cur.num_ands() == best.num_ands() and cur.depth() < best.depth()):
                best = cur
        if (cur.num_ands(), cur.depth()) >= prev:
            break
        if prev[0] - cur.num_ands() <= min_gain * prev[0] and cur.depth() >= prev[1]:
            break                              # converged: a round that removes <0.3% of the ANDs and no depth is not worth its time
    return best
