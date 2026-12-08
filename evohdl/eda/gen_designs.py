"""
gen_designs.py -- programmatic large benchmark generators (no Verilog elaboration, so 1M-gate designs build in seconds).

    gen_multiplier(n)            flat n x n array multiplier (carry-save rows + ripple final add), ~7 n^2 AND nodes
    gen_mac_farm(units, w)       `units` independent copies of a w x w multiply-accumulate (a repeated sub-module: the hierarchical
                                  dedup showcase: every copy is structurally identical)
    gen_adder_tree(width, leaves) wide add-reduce tree of independent operands (control-dominated / non-repeating shape)
    target_ands(kind, n_ands)    pick the size parameter for roughly `n_ands` AND nodes
"""
from __future__ import annotations

from typing import List

from evohdl.eda.aig import Aig


def _full_adder(g: Aig, a: int, b: int, c: int):
    t = g.XOR(a, b)
    s = g.XOR(t, c)
    co = g.OR(g.AND(a, b), g.AND(t, c))
    return s, co


def _mul_into(g: Aig, a: List[int], b: List[int]) -> List[int]:
    n, m = len(a), len(b)
    cols: List[List[int]] = [[] for _ in range(n + m)]
    for i in range(n):
        for j in range(m):
            cols[i + j].append(g.AND(a[i], b[j]))
    # Wallace-style 3:2 compression per column, then ripple
    carry_in: List[List[int]] = [[] for _ in range(n + m + 1)]
    out: List[int] = []
    for k in range(n + m):
        col = cols[k] + carry_in[k]
        while len(col) > 2:
            nxt = []
            while len(col) >= 3:
                s, co = _full_adder(g, col.pop(), col.pop(), col.pop())
                nxt.append(s); carry_in[k + 1].append(co)
            col = nxt + col
        if len(col) == 2:
            s, co = _full_adder(g, col[0], col[1], 0)       # half adder via FA with const 0
            col = [s]; carry_in[k + 1].append(co)
        out.append(col[0] if col else 0)
    return out


def gen_multiplier(n: int) -> Aig:
    g = Aig()
    a = [g.new_input(f"a[{i}]") for i in range(n)]
    b = [g.new_input(f"b[{i}]") for i in range(n)]
    for i, l in enumerate(_mul_into(g, a, b)):
        g.add_output(f"p[{i}]", l)
    return g


def gen_mac_farm(units: int, w: int) -> Aig:
    g = Aig()
    for u in range(units):
        a = [g.new_input(f"u{u}_a[{i}]") for i in range(w)]
        b = [g.new_input(f"u{u}_b[{i}]") for i in range(w)]
        c = [g.new_input(f"u{u}_c[{i}]") for i in range(2 * w)]
        p = _mul_into(g, a, b)
        carry = 0
        for i in range(2 * w):
            s, carry = _full_adder(g, p[i], c[i], carry)
            g.add_output(f"u{u}_y[{i}]", s)
    return g


def gen_adder_tree(width: int, leaves: int) -> Aig:
    g = Aig()
    vals = [[g.new_input(f"x{k}[{i}]") for i in range(width)] for k in range(leaves)]
    while len(vals) > 1:
        nxt = []
        for k in range(0, len(vals) - 1, 2):
            carry, s = 0, []
            for i in range(len(vals[k])):
                bb = vals[k + 1][i] if i < len(vals[k + 1]) else 0
                x, carry = _full_adder(g, vals[k][i], bb, carry)
                s.append(x)
            s.append(carry)
            nxt.append(s)
        if len(vals) % 2:
            nxt.append(vals[-1])
        vals = nxt
    for i, l in enumerate(vals[0]):
        g.add_output(f"y[{i}]", l)
    return g


def target_ands(kind: str, n_ands: int):
    """(factory, description) of a generator sized for about n_ands AND nodes."""
    if kind == "multiplier":
        n = max(2, int(round((n_ands / 7.2) ** 0.5)))
        return (lambda: gen_multiplier(n)), f"{n}x{n} array multiplier"
    if kind == "mac_farm":
        w = 16
        per = 7.2 * w * w + 7 * 2 * w
        units = max(1, int(round(n_ands / per)))
        return (lambda: gen_mac_farm(units, w)), f"{units} x MAC{w} (identical sub-modules)"
    if kind == "adder_tree":
        width = 32
        leaves = max(2, int(round(n_ands / (width * 7.0 * 1.0))) + 1)
        return (lambda: gen_adder_tree(width, leaves)), f"{leaves}-leaf {width}-bit adder tree"
    raise ValueError(kind)
