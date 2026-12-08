"""
choices.py -- structural choices for technology mapping (the idea behind ABC's `dch`).

Several functionally identical AIG variants (raw, rewritten, balanced, ...) are merged into ONE graph. Nodes that
compute the same function (up to complement) in different variants are proven equivalent by SAT sweeping
(evohdl.eda.cec) and recorded as a class: the representative is the node that the rest of the network uses; the
alternative implementations ("members") stay in the graph as dangling nodes. The mapper (techmap.TechMapper.map with
`members=`) then matches cuts of ALL members of a class, so each function can be covered with whichever variant's
structure maps best.

Soundness: every class member was proven equivalent (UNSAT) to its representative; unknown/failed proofs are simply
not recorded. Structural integrity is rechecked by the mapper (class-level topological order with cycle breaking).
"""
from __future__ import annotations

import random
from typing import Dict, List, Sequence, Tuple

from evohdl.eda.aig import Aig, FALSE, import_aig
from evohdl.eda.cec import _prove_equal


def build_choice_network_py(variants: Sequence[Aig], nsim: int = 512, seed: int = 5,
                         max_members_per_class: int = 4) -> Tuple[Aig, Dict[int, List[Tuple[int, int]]], Dict[str, int]]:
    """variants: combinational AIGs with identical inputs/outputs (all equivalent). The FIRST variant defines the
    outputs. Returns (graph, members, stats) with members[rep_var] = [(member_var, phase)] where
    function(member_var) = function(rep_var) ^ phase."""
    first = variants[0]
    if any(v.latches for v in variants):
        raise ValueError("choice networks are built for combinational designs only")
    u = Aig()
    ins = {name: u.new_input(name) for name, _ in first.inputs}
    outs_u: Dict[str, int] = {}
    for i, v in enumerate(variants):
        _, outs, _ = import_aig(u, v, ins)
        if i == 0:
            outs_u = outs
    rng = random.Random(seed)
    mask = (1 << nsim) - 1
    pats = {n: rng.getrandbits(nsim) for n, _ in u.inputs}
    _, _, vals = u.simulate(pats, {}, nsim)
    stats = {"sat_calls": 0, "conflicts": 0, "merged": 0, "unknown": 0, "members": 0}

    new = Aig()
    mp: Dict[int, int] = {0: 0}
    for name, lit in u.inputs:
        mp[lit >> 1] = new.new_input(name)
    reps: Dict[int, List[Tuple[int, int]]] = {0: [(FALSE, 0)]}
    members: Dict[int, List[Tuple[int, int]]] = {}
    key_of = lambda sig: sig if not (sig & 1) else sig ^ mask
    for v in range(1, u.size):
        if u.kind[v] != "a":
            reps.setdefault(key_of(vals[v]), []).append((mp[v], vals[v]))
            continue
        a, b = u.f0[v], u.f1[v]
        before = new.size
        lit = new.AND(mp[a >> 1] ^ (a & 1), mp[b >> 1] ^ (b & 1))
        fresh = (lit >> 1) >= before                      # a genuinely new node (not a structural-hash hit)
        sig = vals[v]
        cands = reps.setdefault(key_of(sig), [])
        merged = False
        for rl, rsig in cands[:4]:
            target = rl ^ (1 if sig != rsig else 0)
            if lit == target:
                merged = True
                break
            r = _prove_equal(new, lit, target, 3000, stats)
            if r == "EQ":
                stats["merged"] += 1
                merged = True
                rv = target >> 1
                if fresh and new.kind[rv] == "a" and len(members.get(rv, ())) < max_members_per_class:
                    members.setdefault(rv, []).append((lit >> 1, (lit & 1) ^ (target & 1)))
                    stats["members"] += 1
                lit = target
                break
            if r == "UNK":
                stats["unknown"] += 1
        mp[v] = lit
        if not merged:
            cands.append((lit, sig))
    for name, lit in first.outputs:
        o = outs_u[name]
        new.add_output(name, mp[o >> 1] ^ (o & 1))
    return new, members, stats


def build_choice_network(variants: Sequence[Aig], nsim: int = 512, seed: int = 5, max_members_per_class: int = 4):
    """Dispatcher: the C++ builder (no node cap) when the kernel is available and EVOHDL_NATIVE != 0, else the Python reference above."""
    from evohdl.eda import native
    if native.available() and nsim == 512 and not any(v.latches for v in variants):
        try:
            return native.build_choice_network(variants, nsim, seed, max_members_per_class)
        except native.Unsupported:
            pass
    return build_choice_network_py(variants, nsim, seed, max_members_per_class)
