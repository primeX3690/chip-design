"""Synthetic multi-module Yosys-JSON generator (what `read_verilog; proc; memory; opt_clean; write_json` emits, without needing Yosys)."""
import json


class Mod:
    def __init__(self, name):
        self.name, self.nb, self.ports, self.cells, self.n = name, 2, {}, {}, 0

    def bits(self, k):
        r = list(range(self.nb, self.nb + k)); self.nb += k; return r

    def port(self, name, direction, k):
        b = self.bits(k); self.ports[name] = {"direction": direction, "bits": b}; return b

    def cell(self, typ, conn, params=None, dirs=None):
        self.n += 1
        c = {"type": typ, "parameters": params or {}, "attributes": {}, "connections": conn}
        if dirs is not None:
            c["port_directions"] = dirs
        self.cells[f"c{self.n}"] = c
        return f"c{self.n}"

    def gate(self, typ, a, b, y=None):
        y = y if y is not None else self.bits(1)[0]
        d = {"A": "input", "B": "input", "Y": "output"}
        self.cell(typ, {"A": [a], "B": [b], "Y": [y]}, dirs=d); return y

    def to_json(self):
        return {"attributes": {}, "ports": self.ports, "cells": self.cells, "netnames": {}}


def bin32(v):
    return format(v, "032b")


def make_design(n_add=4, n_alu=2):
    mods = {}
    fa = Mod("fa"); a = fa.port("a", "input", 1)[0]; b = fa.port("b", "input", 1)[0]; ci = fa.port("cin", "input", 1)[0]
    s_ = fa.port("sum", "output", 1)[0]; co = fa.port("cout", "output", 1)[0]
    t = fa.gate("$_XOR_", a, b); fa.gate("$_XOR_", t, ci, y=s_)
    x1 = fa.gate("$_AND_", a, b); x2 = fa.gate("$_AND_", t, ci); fa.gate("$_OR_", x1, x2, y=co)
    mods["fa"] = fa
    ad = Mod("add4"); A = ad.port("a", "input", 4); Bv = ad.port("b", "input", 4); cin = ad.port("cin", "input", 1)[0]
    S = ad.port("s", "output", 4); cout = ad.port("cout", "output", 1)[0]
    c = cin
    for i in range(4):
        nc = cout if i == 3 else ad.bits(1)[0]
        ad.cell("fa", {"a": [A[i]], "b": [Bv[i]], "cin": [c], "sum": [S[i]], "cout": [nc]})
        c = nc
    mods["add4"] = ad
    # alu: own word-level logic around an add4 child (interleaved): y = op ? (x+y) ^ (x&y) : mux(...) ; uses $and, $xor, $mux, $add
    al = Mod("alu"); X = al.port("x", "input", 4); Y = al.port("y", "input", 4); op = al.port("op", "input", 1)[0]
    R = al.port("r", "output", 4); EQ = al.port("eq", "output", 1)[0]
    andw = al.bits(4); al.cell("$and", {"A": X, "B": Y, "Y": andw}, {"A_WIDTH": bin32(4), "B_WIDTH": bin32(4), "Y_WIDTH": bin32(4)})
    sm = al.bits(4); co2 = al.bits(1)
    al.cell("add4", {"a": X, "b": andw, "cin": ["0"], "s": sm, "cout": co2})
    xw = al.bits(4); al.cell("$xor", {"A": sm, "B": Y, "Y": xw}, {"A_WIDTH": bin32(4), "B_WIDTH": bin32(4), "Y_WIDTH": bin32(4)})
    al.cell("$mux", {"A": xw, "B": andw, "S": [op], "Y": R}, {"WIDTH": bin32(4)})
    al.cell("$eq", {"A": X, "B": Y, "Y": [EQ]}, {"A_WIDTH": bin32(4), "B_WIDTH": bin32(4), "Y_WIDTH": bin32(1)})
    mods["alu"] = al
    top = Mod("top")
    ins = {}
    outs = {}
    for k in range(n_add):
        ins[f"a{k}"] = top.port(f"a{k}", "input", 4); ins[f"b{k}"] = top.port(f"b{k}", "input", 4); ins[f"c{k}"] = top.port(f"c{k}", "input", 1)
        outs[f"s{k}"] = top.port(f"s{k}", "output", 4); outs[f"o{k}"] = top.port(f"o{k}", "output", 1)
        top.cell("add4", {"a": ins[f"a{k}"], "b": ins[f"b{k}"], "cin": ins[f"c{k}"], "s": outs[f"s{k}"], "cout": outs[f"o{k}"]})
    for k in range(n_alu):
        xa = top.port(f"x{k}", "input", 4); ya = top.port(f"y{k}", "input", 4); opk = top.port(f"op{k}", "input", 1)
        rr = top.port(f"r{k}", "output", 4); eqq = top.port(f"eq{k}", "output", 1)
        top.cell("alu", {"x": xa, "y": ya, "op": opk, "r": rr, "eq": eqq})
    mods["top"] = top
    # word-level coverage module
    wl = Mod("wl"); p = wl.port("p", "input", 8); q = wl.port("q", "input", 8); sh = wl.port("sh", "input", 3)
    add = wl.port("add", "output", 8); sub = wl.port("sub", "output", 8); mul = wl.port("mul", "output", 8)
    lt = wl.port("lt", "output", 1); ge = wl.port("ge", "output", 1); xr = wl.port("xr", "output", 1); shl = wl.port("shl", "output", 8)
    prm = lambda **k: {kk: bin32(v) for kk, v in k.items()}
    wl.cell("$add", {"A": p, "B": q, "Y": add}, prm(A_WIDTH=8, B_WIDTH=8, Y_WIDTH=8, A_SIGNED=0, B_SIGNED=0))
    wl.cell("$sub", {"A": p, "B": q, "Y": sub}, prm(A_WIDTH=8, B_WIDTH=8, Y_WIDTH=8, A_SIGNED=0, B_SIGNED=0))
    wl.cell("$mul", {"A": p, "B": q, "Y": mul}, prm(A_WIDTH=8, B_WIDTH=8, Y_WIDTH=8, A_SIGNED=0, B_SIGNED=0))
    wl.cell("$lt", {"A": p, "B": q, "Y": lt}, prm(A_WIDTH=8, B_WIDTH=8, Y_WIDTH=1, A_SIGNED=0, B_SIGNED=0))
    wl.cell("$ge", {"A": p, "B": q, "Y": ge}, prm(A_WIDTH=8, B_WIDTH=8, Y_WIDTH=1, A_SIGNED=0, B_SIGNED=0))
    wl.cell("$reduce_xor", {"A": p, "Y": xr}, prm(A_WIDTH=8, Y_WIDTH=1))
    wl.cell("$shl", {"A": p, "B": sh, "Y": shl}, prm(A_WIDTH=8, B_WIDTH=3, Y_WIDTH=8, A_SIGNED=0, B_SIGNED=0))
    mods["wl"] = wl
    return {"creator": "synthetic fixture (Yosys write_json schema)", "modules": {k: m.to_json() for k, m in mods.items()}}


if __name__ == "__main__":
    import sys
    json.dump(make_design(), open(sys.argv[1] if len(sys.argv) > 1 else "tests/fixtures/hier_adders.json", "w"), indent=1)
