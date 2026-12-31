"""
techmap.py -- cut-based technology mapping of an AIG onto a Liberty library (rewritten, mapper v2).

Algorithm
  1. Priority-cut enumeration, up to K=6 leaves per cut (K<=MAXK), truth tables via bit-parallel cone evaluation.
  2. Boolean matching against every library cell under all input permutations and input negations. The match table
     is built per cell FUNCTION (the smallest-area cell of each function, plus the fastest) by orbit search over
     adjacent-swap / negate generators on the truth table, so 5- and 6-input cells (a2111o, a222oi, mux4, ...) are
     matched too. Output polarity is handled per (node, phase); inverters bridge phases.
  3. Forward dynamic programming by area flow (or arrival time for objective="delay"), then two further flow rounds
     that use the REAL reference counts of the previous cover, then exact-area recovery passes
     (ref / deref of the cover cone, Mishchenko-style); for objective="delay" recovery respects required times.
  4. The cover is instantiated into a Netlist (each (node, phase) built once).
Mapped netlists are verified in the tests by converting back to an AIG and proving equivalence with the in-house CEC.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Dict, List, Optional, Tuple

from evohdl.eda.aig import Aig
from evohdl.eda.liberty import LibCell, Library
from evohdl.eda.netlist import CONST0, CONST1, Netlist

NOMINAL_SLEW, NOMINAL_LOAD = 0.08, 0.010
MAXK = 6
INF = float("inf")


def capacitance_aware_mapping_library(lib: Library) -> Library:
    """Return an ASAP7 mapping cost view. Keep the physical Liberty for STA and PPA."""
    if "asap7" not in lib.name.lower():
        return lib
    pin_cap_cost = 16.0  # Library area units per pF of characterized input capacitance.
    cells = {name: replace(cell, area=cell.area + pin_cap_cost * sum(cell.pins[p].capacitance for p in cell.input_pins))
             if not cell.is_ff and not cell.clock_gate else cell for name, cell in lib.cells.items()}
    return replace(lib, name=f"{lib.name}_load_cost_16", cells=cells)


def nominal_delay(cell: LibCell) -> float:
    """Typical cell delay (ns) at a nominal slew/load, worst of rise/fall over all arcs."""
    best = 0.0
    for pin in cell.pins.values():
        for arc in pin.arcs:
            for key in ("cell_rise", "cell_fall"):
                t = arc.tables.get(key)
                if t:
                    best = max(best, t.lookup(NOMINAL_SLEW, NOMINAL_LOAD))
    return best or 0.05


# ---------------------------------------------------------------------------- truth-table machinery
def _var_pattern(i: int, m: int) -> int:
    pat = 0
    for p in range(1 << m):
        if (p >> i) & 1:
            pat |= 1 << p
    return pat


FULL = {m: (1 << (1 << m)) - 1 for m in range(0, MAXK + 1)}
VP = {m: [_var_pattern(i, m) for i in range(m)] for m in range(1, MAXK + 1)}
NV = {m: [FULL[m] ^ VP[m][i] for i in range(m)] for m in range(1, MAXK + 1)}


def cone_tt(aig: Aig, v: int, leaves: Tuple[int, ...]) -> int:
    """Truth table of node v over the given cut leaves (leaf i = variable i). Iterative post-order."""
    m = len(leaves)
    full = FULL[m]
    memo: Dict[int, int] = {0: 0}
    for i, lv in enumerate(leaves):
        memo[lv] = VP[m][i]
    stack = [v]
    while stack:
        x = stack[-1]
        if x in memo:
            stack.pop()
            continue
        a, b = aig.f0[x] >> 1, aig.f1[x] >> 1
        need = [y for y in (a, b) if y not in memo]
        if need:
            stack.extend(need)
            continue
        va = memo[a] ^ (full if aig.f0[x] & 1 else 0)
        vb = memo[b] ^ (full if aig.f1[x] & 1 else 0)
        memo[x] = va & vb
        stack.pop()
    return memo[v]


_EXP_CACHE: Dict[tuple, int] = {}


def _insert_var(tt: int, m: int, j: int) -> int:
    """Truth table over m variables -> over m+1 variables with a new (don't-care) variable at position j."""
    s = 1 << j
    chunk = (1 << s) - 1
    res = 0
    for c in range((1 << m) // s):
        piece = (tt >> (c * s)) & chunk
        res |= (piece | (piece << s)) << (c * 2 * s)
    return res


def expand_tt(tt: int, fr: Tuple[int, ...], to: Tuple[int, ...]) -> int:
    """Re-express a truth table over sorted leaves `fr` as one over the sorted superset `to`."""
    if fr == to:
        return tt
    pos = tuple(to.index(x) for x in fr)
    key = (tt, pos, len(to))
    r = _EXP_CACHE.get(key)
    if r is None:
        present = set(pos)
        cur, curm = tt, len(fr)
        for j in range(len(to)):
            if j not in present:
                cur = _insert_var(cur, curm, j)
                curm += 1
        _EXP_CACHE[key] = r = cur
    return r


def reduce_support(tt: int, leaves: Tuple[int, ...]) -> Tuple[int, Tuple[int, ...]]:
    """Drop leaves the function does not depend on (returns a compacted truth table)."""
    m = len(leaves)
    keep = [i for i in range(m) if ((tt >> (1 << i)) ^ tt) & NV[m][i]]
    if len(keep) == m:
        return tt, leaves
    k = len(keep)
    out = 0
    for q in range(1 << k):
        p = 0
        for j in range(k):
            if (q >> j) & 1:
                p |= 1 << keep[j]
        if (tt >> p) & 1:
            out |= 1 << q
    return out, tuple(leaves[i] for i in keep)


def npn_orbit(f: int, n: int) -> Dict[int, Tuple[Tuple[int, ...], Tuple[int, ...]]]:
    """All truth tables reachable from f by input permutation + input negation: tt -> (perm, neg), meaning
    'cell input pin j is fed by cut leaf perm[j], complemented if neg[j]'. BFS over adjacent-swap and negate
    generators implemented with bit masks (no per-minterm loops)."""
    full = FULL[n]
    ident = tuple(range(n))
    seen = {f: (ident, (0,) * n)}
    frontier = [f]
    negs = [(VP[n][i], NV[n][i], 1 << i) for i in range(n)]
    swaps = []
    for i in range(n - 1):
        A = VP[n][i] & NV[n][i + 1]
        B = NV[n][i] & VP[n][i + 1]
        swaps.append((A, B, full ^ A ^ B, 1 << i))
    while frontier:
        nxt = []
        for tt in frontier:
            perm, neg = seen[tt]
            for i, (M1, M0, s) in enumerate(negs):
                t2 = ((tt & M1) >> s) | ((tt & M0) << s)
                if t2 not in seen:
                    j = perm.index(i)
                    nn = list(neg)
                    nn[j] ^= 1
                    seen[t2] = (perm, tuple(nn))
                    nxt.append(t2)
            for i, (A, B, keep, s) in enumerate(swaps):
                t2 = (tt & keep) | ((tt & A) << s) | ((tt & B) >> s)
                if t2 not in seen:
                    pp = tuple(i + 1 if x == i else i if x == i + 1 else x for x in perm)
                    seen[t2] = (pp, neg)
                    nxt.append(t2)
        frontier = nxt
    return seen


_MATCH_CACHE: Dict[tuple, Dict[Tuple[int, int], list]] = {}

# candidate = (kind, area, delay, fanins, payload); fanins = tuple of (var, phase) keys
Cand = Tuple[str, float, float, tuple, object]


class TechMapper:
    DEFAULT_RECOVERY = 3

    def __init__(self, lib: Library, objective: str = "area", k: int = 6, max_cuts: int = 12,
                 recovery_passes: Optional[int] = None):
        if objective not in ("area", "delay"):
            raise ValueError("objective must be 'area' or 'delay'")
        if not 2 <= k <= MAXK:
            raise ValueError(f"k must be in 2..{MAXK}")
        self.lib, self.objective, self.k, self.max_cuts = lib, objective, k, max_cuts
        import os
        self.pareto_k = int(os.environ.get("EVOHDL_PARETO_K", "0") or 0)             # >0: per-node Pareto-frontier DP (C++ mapper, delay objective)
        self.delay_slack = float(os.environ.get("EVOHDL_DELAY_SLACK", "0") or 0)      # Pareto: relax the required time of the area recovery (delay objective only)
        self.recovery_passes = TechMapper.DEFAULT_RECOVERY if recovery_passes is None else recovery_passes
        invs = []
        for c in lib.combinational_cells():
            if len(c.input_pins) == 1 and len(c.output_pins) == 1 and c.truth_table(c.input_pins) == 0b01:
                invs.append(c)
        if not invs:
            raise ValueError("library has no inverter cell (needed to bridge signal phases)")
        self.inv = min(invs, key=lambda c: (c.area, c.name))
        self.inv_in, self.inv_out = self.inv.input_pins[0], self.inv.output_pins[0]
        self.inv_delay = nominal_delay(self.inv)
        self._delay = {c.name: nominal_delay(c) for c in lib.combinational_cells()}
        self.match = self._build_matches()
        if not any(key[0] == 2 for key in self.match):
            raise ValueError("library has no 2-input cells; cannot map an AIG")

    # ------------------------------------------------------------------ matching table
    def _build_matches(self) -> Dict[Tuple[int, int], list]:
        lib, k = self.lib, self.k
        ck = (lib.name, tuple(sorted(lib.cells)), k)
        if ck in _MATCH_CACHE:
            return _MATCH_CACHE[ck]
        groups: Dict[Tuple[int, int], List[LibCell]] = {}
        for cell in lib.combinational_cells():
            pins = cell.input_pins
            n = len(pins)
            if n < 2 or n > k or len(cell.output_pins) != 1:      # multi-output cells (adders) are not mapped
                continue
            groups.setdefault((n, cell.truth_table(pins)), []).append(cell)
        table: Dict[Tuple[int, int], list] = {}
        for (n, f), cells in groups.items():
            picks = {min(cells, key=lambda c: (c.area, c.name)).name,
                     min(cells, key=lambda c: (self._delay[c.name], c.area, c.name)).name}
            for tt, (perm, neg) in npn_orbit(f, n).items():
                lst = table.setdefault((n, tt), [])
                for nm in sorted(picks):
                    lst.append((nm, perm, neg))
        _MATCH_CACHE[ck] = table
        return table

    def _key(self, cost: float, arr: float):
        return (cost, arr) if self.objective == "area" else (arr, cost)

    # ------------------------------------------------------------------ mapping
    @staticmethod
    def _validate_members(aig: Aig, members) -> Dict[int, List[Tuple[int, int]]]:
        """Drop choice members that are referenced as fanins by other nodes (they must stay dangling alternatives)."""
        referenced = set()
        for v in range(1, aig.size):
            if aig.kind[v] == "a":
                referenced.add(aig.f0[v] >> 1)
                referenced.add(aig.f1[v] >> 1)
        out = {}
        for r, lst in members.items():
            keep = [(m, p) for m, p in lst if m not in referenced and aig.kind[m] == "a" and aig.kind[r] == "a"]
            if keep:
                out[r] = keep
        return out

    @staticmethod
    def _class_order(aig: Aig, members: Dict[int, List[Tuple[int, int]]]):
        """Topological order of choice classes (DFS over fanins of the representative AND of all its members); members that
        would create a dependency cycle are dropped. Returns (order of representative vars, pruned members)."""
        member_set = {m for lst in members.values() for m, _ in lst}
        ands = [v for v in range(1, aig.size) if aig.kind[v] == "a" and v not in member_set]
        if not members:
            return ands, members
        members = {r: list(l) for r, l in members.items()}
        for _attempt in range(100000):
            def edges(r):
                es = [(aig.f0[r] >> 1, None), (aig.f1[r] >> 1, None)]
                for m, _p in members.get(r, ()):
                    es += [(aig.f0[m] >> 1, m), (aig.f1[m] >> 1, m)]
                return es
            state: Dict[int, int] = {}
            order: List[int] = []
            culprit = None
            for root in ands:
                if state.get(root):
                    continue
                state[root] = 1
                stack = [(root, iter(edges(root)), None)]          # (node, edge iterator, member through which it was entered)
                while stack and culprit is None:
                    r, it, _via = stack[-1]
                    pushed = False
                    for d, src in it:
                        if aig.kind[d] != "a":
                            continue
                        st = state.get(d, 0)
                        if st == 0:
                            state[d] = 1
                            stack.append((d, iter(edges(d)), src))
                            pushed = True
                            break
                        if st == 1:
                            if src is not None:
                                culprit = (r, src)
                            else:                       # a representative edge closes a cycle that runs through member edges:
                                idx = max(i for i in range(len(stack)) if stack[i][0] == d)     # drop the latest member edge on it
                                for j in range(len(stack) - 1, idx, -1):
                                    if stack[j][2] is not None:
                                        culprit = (stack[j - 1][0], stack[j][2])
                                        break
                                if culprit is None:
                                    raise ValueError("combinational cycle in the representative network")
                            break
                    if culprit is not None:
                        break
                    if not pushed:
                        state[r] = 2
                        order.append(r)
                        stack.pop()
                if culprit is not None:
                    break
            if culprit is None:
                return order, members
            r, m = culprit
            members[r] = [(x, p) for x, p in members[r] if x != m]
        raise ValueError("could not break choice cycles")

    def map(self, aig: Aig, name: str = "top", clock: str = "clk", members=None) -> Netlist:
        """Map the AIG. `members` (from choices.build_choice_network) = {rep var: [(member var, phase)]}: functionally
        equivalent alternative structures whose cuts are matched as well (structural choices)."""
        from evohdl.eda import native
        if native.available():                  # C++ mapper (exact port of the DP below, incl. choice classes; EVOHDL_NATIVE=0 forces Python)
            return native.map_netlist(self, aig, name, clock, members=members or None)
        if members:
            members = self._validate_members(aig, members)
        else:
            aig = aig.cleanup()
            members = {}
        order, members = self._class_order(aig, members) if members else (None, {})
        member_set = {m for lst in members.values() for m, _ in lst}
        lib, inv_a, inv_d = self.lib, self.inv.area, self.inv_delay
        n = aig.size
        fan = [0] * n
        for v in range(1, n):
            if aig.kind[v] == "a" and v not in member_set:
                fan[aig.f0[v] >> 1] += 1
                fan[aig.f1[v] >> 1] += 1
        roots = [l for l in aig._roots() if (l >> 1) != 0]
        for l in roots:
            fan[l >> 1] += 1

        cands: Dict[Tuple[int, int], List[Cand]] = {}
        choice: Dict[Tuple[int, int], Cand] = {}
        cost: Dict[Tuple[int, int], float] = {}
        arr: Dict[Tuple[int, int], float] = {}
        est = [max(1.0, float(f)) for f in fan]

        def select(v: int):
            """Pick the best candidate for both phases of node v by area flow / arrival, inverter as bridge."""
            best: List[Optional[Tuple[tuple, Cand, float, float]]] = [None, None]
            for ph in (0, 1):
                for cd in cands[(v, ph)]:
                    c, a = cd[1], 0.0
                    for f in cd[3]:
                        c += cost[f] / est[f[0]]
                        if arr[f] > a:
                            a = arr[f]
                    a += cd[2]
                    key = self._key(c, a)
                    if best[ph] is None or key < best[ph][0]:
                        best[ph] = (key, cd, c, a)
            for ph in (0, 1):
                o = best[1 - ph]
                if o is None:
                    continue
                c, a = o[2] + inv_a, o[3] + inv_d
                key = self._key(c, a)
                if best[ph] is None or key < best[ph][0]:
                    if best[1 - ph][1][0] != "inv":
                        best[ph] = (key, ("inv", inv_a, inv_d, ((v, 1 - ph),), None), c, a)
            if best[0] is None or best[1] is None:
                raise ValueError(f"no library match for node {v} (library too small?)")
            for ph in (0, 1):
                _, cd, c, a = best[ph]
                choice[(v, ph)], cost[(v, ph)], arr[(v, ph)] = cd, c, a

        # ---- pass 1: cut enumeration + matching + first selection (topological) ------------------------------
        cutlist: Dict[int, List[Tuple[Tuple[int, ...], int]]] = {}
        for v in range(1, n):
            if aig.kind[v] != "a":
                cutlist[v] = [((v,), 0b10)]
                choice[(v, 0)], cost[(v, 0)], arr[(v, 0)] = ("leaf", 0.0, 0.0, (), None), 0.0, 0.0
                choice[(v, 1)] = ("inv", inv_a, inv_d, ((v, 0),), None)
                cost[(v, 1)], arr[(v, 1)] = inv_a, inv_d
                cands[(v, 0)] = []
                cands[(v, 1)] = []
        if order is None:
            order = [v for v in range(1, n) if aig.kind[v] == "a"]
        for v in order:
            merged: Dict[Tuple[int, ...], tuple] = {}
            for sv, sp in [(v, 0)] + members.get(v, []):
                fa, fb = aig.f0[sv], aig.f1[sv]
                a, b = fa >> 1, fb >> 1
                for la, ta in cutlist[a] if a else [((), 0)]:
                    for lb, tb in cutlist[b] if b else [((), 0)]:
                        u = tuple(sorted(set(la) | set(lb)))
                        if len(u) <= self.k and v not in u and u not in merged:
                            merged[u] = (la, ta, fa & 1, lb, tb, fb & 1, sp)
            ms = sorted(merged, key=lambda c: (len(c), c))
            kept_sets: List[frozenset] = []
            kept: List[Tuple[int, ...]] = []
            for c in ms:                                         # drop dominated (superset) cuts
                fs = frozenset(c)
                if not any(o <= fs for o in kept_sets):
                    kept_sets.append(fs)
                    kept.append(c)
            cut_tt: Dict[Tuple[int, ...], int] = {}
            for cut in kept:                                     # truth table of the class function over the cut
                la, ta, ca, lb, tb, cb, sp = merged[cut]
                full = FULL[len(cut)]
                xa = expand_tt(ta, la, cut) ^ (full if ca else 0)
                xb = expand_tt(tb, lb, cut) ^ (full if cb else 0)
                cut_tt[cut] = (xa & xb) ^ (full if sp else 0)
            scored = []
            per_cut: Dict[Tuple[int, ...], List[Tuple[int, Cand]]] = {}
            for cut in kept:
                if not cut:
                    continue
                tt, leaves = reduce_support(cut_tt[cut], cut)
                m = len(leaves)
                lst: List[Tuple[int, Cand]] = []
                best_score = INF
                for ph in (0, 1):
                    target = tt if ph == 0 else tt ^ FULL[m]
                    if m == 0:
                        lst.append((ph, ("const", 0.0, 0.0, (), CONST1 if target & 1 else CONST0)))
                        best_score = min(best_score, 0.0)
                        continue
                    if m == 1:
                        pol = 0 if target == 0b10 else 1
                        lst.append((ph, ("wire", 0.0, 0.0, ((leaves[0], pol),), None)))
                        best_score = min(best_score, cost[(leaves[0], pol)] / est[leaves[0]])
                        continue
                    for nm, perm, neg in self.match.get((m, target), ()):
                        cell = lib.cells[nm]
                        fin = tuple((leaves[perm[j]], neg[j]) for j in range(m))
                        c = cell.area + sum(cost[f] / est[f[0]] for f in fin)
                        best_score = min(best_score, c)
                        lst.append((ph, ("cell", cell.area, self._delay[nm], fin, nm)))
                scored.append((best_score, len(cut), cut))
                per_cut[cut] = lst
            scored.sort()
            top = [s[2] for s in scored if s[0] < INF][: self.max_cuts]
            extra = [s[2] for s in scored if s[0] == INF][:3]
            keep_cuts = top + extra
            seen0: set = set()
            seen1: set = set()
            c0: List[Cand] = []
            c1: List[Cand] = []
            for cut in top:
                for ph, cd in per_cut[cut]:
                    sig = (cd[0], cd[4], cd[3])
                    if ph == 0:
                        if sig not in seen0:
                            seen0.add(sig)
                            c0.append(cd)
                    elif sig not in seen1:
                        seen1.add(sig)
                        c1.append(cd)
            cands[(v, 0)], cands[(v, 1)] = c0, c1
            cutlist[v] = [(c, cut_tt[c]) for c in keep_cuts] + [((v,), 0b10)]
            select(v)

        # ---- flow rounds with the real reference counts of the previous cover ------------------------------
        refs: Dict[Tuple[int, int], int] = {}

        def ref(key) -> float:
            c = refs.get(key, 0)
            refs[key] = c + 1
            if c:
                return 0.0
            cd = choice[key]
            a = cd[1]
            for f in cd[3]:
                a += ref(f)
            return a

        def deref(key) -> float:
            refs[key] -= 1
            if refs[key]:
                return 0.0
            cd = choice[key]
            a = cd[1]
            for f in cd[3]:
                a += deref(f)
            return a

        def rebuild_refs():
            refs.clear()
            for l in roots:
                ref((l >> 1, l & 1))

        for _ in range(2):
            rebuild_refs()
            tot = [0] * n
            for (v, _p), c in refs.items():
                tot[v] += c
            est = [max(1.0, float(t)) for t in tot]
            for v in order:
                select(v)

        # ---- exact-area recovery -------------------------------------------------------------------------------
        rebuild_refs()
        if self.recovery_passes:
            req_out = max((arr[(l >> 1, l & 1)] for l in roots), default=0.0) if self.objective == "delay" else INF
            for _ in range(self.recovery_passes):
                rebuild_refs()
                req = self._required(order, roots, choice, refs, req_out)
                changed = 0
                for v in order:
                    for ph in (0, 1):
                        key = (v, ph)
                        if refs.get(key, 0) == 0:
                            continue
                        cur = choice[key]
                        for f in cur[3]:
                            deref(f)
                        pool = list(cands[key])
                        if choice[(v, 1 - ph)][0] != "inv":
                            pool.append(("inv", inv_a, inv_d, ((v, 1 - ph),), None))
                        best = None
                        for cd in pool:
                            a_in = 0.0
                            for f in cd[3]:
                                if arr[f] > a_in:
                                    a_in = arr[f]
                            a_out = a_in + cd[2]
                            if a_out > req.get(key, INF) + 1e-12 and cd is not cur:
                                continue
                            ar = cd[1]
                            for f in cd[3]:
                                ar += ref(f)
                            for f in cd[3]:
                                deref(f)
                            k2 = (ar, a_out) if self.objective == "area" else (ar, a_out)
                            if best is None or k2 < best[0]:
                                best = (k2, cd, a_out)
                        if best is None:                      # nothing meets timing: keep what we had
                            best = (None, cur, arr[key])
                        if best[1] is not cur:
                            changed += 1
                        choice[key], arr[key] = best[1], best[2]
                        for f in choice[key][3]:
                            ref(f)
                if not changed:
                    break
            rebuild_refs()

        return self._instantiate(aig, name, clock, choice)

    @staticmethod
    def _required(order, roots, choice, refs, req_out):
        req: Dict[Tuple[int, int], float] = {}
        if req_out == INF:
            return req
        for l in roots:
            k = (l >> 1, l & 1)
            req[k] = min(req.get(k, INF), req_out)
        keys = sorted((k for k in refs if refs[k] > 0), key=lambda k: (-k[0], -k[1]))
        for k in keys:
            cd = choice[k]
            r = req.get(k, INF)
            for f in cd[3]:
                req[f] = min(req.get(f, INF), r - cd[2])
        return req

    # ------------------------------------------------------------------ netlist construction
    def _instantiate(self, aig: Aig, name: str, clock: str, choice) -> Netlist:
        lib = self.lib
        nl = Netlist(name)
        nl.inputs = [n for n, _ in aig.inputs]
        nl.outputs = [n for n, _ in aig.outputs]
        net_of: Dict[Tuple[int, int], str] = {}
        for nme, lit in aig.inputs:
            net_of[(lit >> 1, 0)] = nme
        for l in aig.latches:
            net_of[(l["q"] >> 1, 0)] = l["name"]

        def realize(v: int, ph: int) -> str:
            if v == 0:
                return CONST1 if ph else CONST0
            key = (v, ph)
            if key in net_of:
                return net_of[key]
            cd = choice[key]
            kind = cd[0]
            if kind == "inv" or kind == "leaf":
                src = realize(v, 1 - ph)
                out = nl.fresh_net()
                nl.add_cell(self.inv.name, {self.inv_in: src, self.inv_out: out})
            elif kind == "wire":
                out = realize(*cd[3][0])
            elif kind == "const":
                out = cd[4]
            else:
                cell = lib.cells[cd[4]]
                pins = cell.input_pins
                conns = {pins[j]: realize(*cd[3][j]) for j in range(len(pins))}
                out = nl.fresh_net()
                conns[cell.output_pins[0]] = out
                nl.add_cell(cd[4], conns)
            net_of[key] = out
            return out

        for oname, lit in aig.outputs:
            nl.aliases[oname] = realize(lit >> 1, lit & 1)
        ffs = lib.ff_cells()
        if aig.latches:
            if not ffs:
                raise ValueError("design has registers but the library has no flip-flop cell")
            plain = [f for f in ffs if sorted(f.input_pins) == ["CLK", "D"] and f.output_pins == ["Q"]] or ffs
            ff = min(plain, key=lambda f: (f.area, f.name))
            nl.clock = clock
            if clock not in nl.inputs:
                nl.inputs.append(clock)
            for l in aig.latches:
                if l["next"] is None:
                    raise ValueError(f"register {l['name']} has no next-state function")
                d = realize(l["next"] >> 1, l["next"] & 1)
                nl.add_cell(ff.name, {"D": d, "CLK": clock, "Q": l["name"]})
        return nl


def techmap(aig: Aig, lib: Library, objective: str = "area", name: str = "top", k: int = 6) -> Netlist:
    return TechMapper(lib, objective, k=k).map(aig, name)
