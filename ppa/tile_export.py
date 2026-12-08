"""Export an RL tile: golden RTL (from the AIG) and the mapped, sized gate netlist the C++ tile flow stored."""
from __future__ import annotations

import struct

import numpy as np

from evohdl.eda import native, native_hier as nh
from evohdl.eda.netlist import CONST0, CONST1, Netlist

TILE_SEED, TILE_ANDS = 1 + 77, 8000          # same tile as scripts/rl_report_run.py (7,717 ANDs)
BASE_PARAMS = {"effort": 1, "rounds": 1, "size_iters": 12, "pareto_k": 2, "recovery": 2, "act_words": 4,
               "max_cuts": 6, "period": 10.0, "freq_mhz": 100.0, "global_size": 1}


def proxy_tile():
    """-> (NativeAig for synthesis, golden python Aig with Verilog-safe names and a `clk` input)."""
    nat = nh.gen_irregular(TILE_SEED, TILE_ANDS, 128, 64)
    nl = nat.info()["latches"]
    nat.latch_names = [f"r{j}" for j in range(nl)]                 # the generator leaves latches unnamed
    g = native.from_native(nat)
    g.inputs = [(f"i_{k}", lit) for k, (_, lit) in enumerate(g.inputs)]
    g.outputs = [(f"o_{k}", lit) for k, (_, lit) in enumerate(g.outputs)]
    if nl:
        g.new_input("clk")
    return nat, g


def aig_to_rtl(g, top: str) -> str:
    name = {lit >> 1: n for n, lit in g.inputs}
    name.update({l["q"] >> 1: l["name"] for l in g.latches})

    def ref(lit):
        if lit >> 1 == 0:
            return "1'b1" if lit & 1 else "1'b0"
        return ("~" if lit & 1 else "") + name[lit >> 1]
    body = []
    for v in range(1, g.size):
        if g.kind[v] == "a":
            name[v] = f"w{v}"
            body.append(f"  wire w{v} = {ref(g.f0[v])} & {ref(g.f1[v])};")
    ports = [f"input {n}" for n, _ in g.inputs] + [f"output {n}" for n, _ in g.outputs]
    out = [f"module {top} (", "  " + ",\n  ".join(ports), ");"]
    out += [f"  reg {l['name']};" for l in g.latches] + body
    out += [f"  assign {n} = {ref(lit)};" for n, lit in g.outputs]
    if g.latches:
        out += ["  always @(posedge clk) begin"] + [f"    {l['name']} <= {ref(l['next'])};" for l in g.latches] + ["  end"]
    return "\n".join(out + ["endmodule"]) + "\n"


class _Reader:
    def __init__(self, data: bytes):
        self.d, self.n = data, 0

    def raw(self, size):
        if self.n + size > len(self.d):
            raise ValueError("truncated tile record")
        b = self.d[self.n:self.n + size]
        self.n += (size + 7) & ~7
        return b

    def pod(self):
        return struct.unpack("<i", self.raw(4))[0]

    def vec(self, dtype):
        count = struct.unpack("<Q", self.raw(8))[0]
        return np.frombuffer(self.raw(count * np.dtype(dtype).itemsize), dtype=dtype)


def netlist_from_store(hl, store: str, tile_id: int, golden, top: str) -> Netlist:
    data = nh.store_get(store, 1, tile_id)                        # 1 = TK_MAPPED (native/tile_store.hpp)
    if data is None:
        raise ValueError("mapped netlist not found in the tile store")
    r = _Reader(data)
    nnets, nc, nff = r.pod(), r.pod(), r.pod()
    ctype, cin, cout = r.vec("<i4"), r.vec("<i4"), r.vec("<i4")
    fftype, ffq, ffd = r.vec("<i4"), r.vec("<i4"), r.vec("<i4")      # order of ser_tnl() in native/ilm.cpp
    in_ids, _, out_ids = r.vec("<i4"), r.vec("<f8"), r.vec("<i4")
    inputs = [n for n, _ in golden.inputs if n != "clk"]
    if len(ctype) != nc or len(ffq) != nff or len(in_ids) != len(inputs) or len(out_ids) != len(golden.outputs) \
            or nff != len(golden.latches):
        raise ValueError("tile record does not match the design (format drift?)")
    names = {int(net): n for net, n in zip(in_ids, inputs)}
    names.update({int(q): l["name"] for q, l in zip(ffq, golden.latches)})
    driven = {int(x) for x in cout} | set(names)

    def net(i):
        i = int(i)
        if i not in driven:
            if i in (0, 1):
                return (CONST0, CONST1)[i]
            raise ValueError(f"undriven net {i}")
        return names.get(i, f"n{i}_")
    lib, cells = hl.lib, hl.tl.cell_names
    nl = Netlist(top, inputs=[n for n, _ in golden.inputs], outputs=[n for n, _ in golden.outputs],
                 clock="clk" if nff else None)
    for c in range(nc):
        lc = lib.cells[cells[ctype[c]]]
        pins = {p: net(cin[6 * c + j]) for j, p in enumerate(lc.input_pins)}
        pins[lc.output_pins[0]] = net(cout[c])
        nl.add_cell(lc.name, pins)
    for k in range(nff):
        nl.add_cell(cells[fftype[k]], {"CLK": "clk", "D": net(ffd[k]), "Q": net(ffq[k])})
    for (n, _), i in zip(golden.outputs, out_ids):
        nl.aliases[n] = net(i)
    return nl


def synth_design(hl, nat, golden, params: dict, store: str, top: str):
    """Run the tile flow with `params` -> (result dict, exported Netlist). Raises unless proven equivalent."""
    res = nh.run_tile(hl, nat, {**params, "lec": 1}, store)
    if res.get("rc") or res.get("lec") != 1:
        raise RuntimeError(f"tile synthesis not verified: {res}")
    return res, netlist_from_store(hl, store, int(res["id"], 16), golden, top)


def from_rtl(source: str, top: str):
    """A combinational or posedge-flop RTL module as (NativeAig, golden Aig with Verilog-safe scalar port names)."""
    import re
    from evohdl.eda.elaborate import elaborate
    g = elaborate(source, top).cleanup()

    def safe(n):
        return re.sub(r"[^A-Za-z0-9_]", "_", n)
    g.inputs = [(safe(n), lit) for n, lit in g.inputs if n != "clk"] + [(n, lit) for n, lit in g.inputs if n == "clk"]
    if len(g.inputs) and g.inputs[-1][0] == "clk" and g.latches:
        raise ValueError("export of clocked RTL designs is not supported yet; use the gate-netlist input")
    g.outputs = [(safe(n), lit) for n, lit in g.outputs]
    if g.latches:
        raise ValueError("export of sequential RTL designs is not supported yet")
    return native.to_native(g), g
