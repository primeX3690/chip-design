"""
netlist_read.py -- read a gate-level structural Verilog netlist (Yosys `write_verilog -noattr` style, or our own writer)
into the Netlist IR, so *any* mapper's result (Yosys/ABC included) can be analysed by the same STA/power engine and
proved equivalent to the RTL with the same SAT checker. Scalar and bus ports, `assign` aliases and 1'h0/1'h1 constants.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

from evohdl.eda.liberty import Library
from evohdl.eda.netlist import Netlist, CONST0, CONST1

_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)


def _bits(name: str, rng: Optional[str]) -> List[str]:
    if not rng:
        return [name]
    hi, lo = (int(x) for x in rng.strip("[]").split(":"))
    step = -1 if hi >= lo else 1
    return [f"{name}[{i}]" for i in range(hi, lo + step, step)]


_MANGLED = re.compile(r"^(.+)_(\d+)_$")
_UNMANGLE = False


def _net(tok: str) -> str:
    tok = tok.strip()
    m = re.fullmatch(r"\d+'[hHbB]([01xX])", tok)
    if m:
        return CONST1 if m.group(1) == "1" else CONST0
    tok = re.sub(r"\s+", "", tok.lstrip("\\"))
    if _UNMANGLE:
        m = _MANGLED.match(tok)
        if m:
            return f"{m.group(1)}[{m.group(2)}]"
    return tok


def read_verilog_netlist(text: str, lib: Library, top: Optional[str] = None, unmangle: bool = False) -> Netlist:
    """`unmangle=True` maps this repo's writer names (`s_0_`) back to bus bits (`s[0]`)."""
    global _UNMANGLE
    _UNMANGLE = unmangle
    try:
        return _read(text, lib, top)
    finally:
        _UNMANGLE = False


def _read(text: str, lib: Library, top: Optional[str]) -> Netlist:
    text = _COMMENT.sub("", text)
    mods = re.findall(r"\bmodule\s+(\\?\S+?)\s*\(.*?\);(.*?)\bendmodule", text, re.S)
    if not mods:
        raise ValueError("no module found")
    name, body = next(((n, b) for n, b in mods if top and n.lstrip("\\") == top), mods[-1])
    nl = Netlist(name.lstrip("\\"))
    for m in re.finditer(r"\b(input|output)\b\s*(\[[^\]]+\])?\s*([^;]+);", body):
        for n in m.group(3).split(","):
            n = _net(n) if _UNMANGLE else n.strip().lstrip("\\")
            if n:
                (nl.inputs if m.group(1) == "input" else nl.outputs).extend(_bits(n, m.group(2)))
    for m in re.finditer(r"\bassign\s+(.+?)\s*=\s*(.+?);", body):
        nl.aliases[_net(m.group(1))] = _net(m.group(2))
    for m in re.finditer(r"(?:\(\*([^*]*?)\*\)\s*)?\b(\w+)\s+(\\?\S+)\s*\((\s*\.[^;]*?)\)\s*;", body):
        attrs, ctype, iname, conns = m.group(1), m.group(2), m.group(3).lstrip("\\"), m.group(4)
        if ctype not in lib.cells:
            continue
        pins = {p: _net(n) for p, n in re.findall(r"\.(\w+)\s*\(([^()]*)\)", conns)}
        c = nl.add_cell(ctype, pins)
        c.name = iname
        if attrs:
            c.attributes = tuple(k for k in ("keep", "DONT_TOUCH", "NO_RETIME", "dont_touch", "no_retime")
                                 if re.search(rf"\b{k}\b(?:\s*=\s*1\b|\s*(?:,|$))", attrs))
        lc = lib.cells[ctype]
        if lc.is_ff and lc.ff_clocked_on:
            cp = re.sub(r"[^A-Za-z0-9_]", "", lc.ff_clocked_on)       # "CLK" / "!CLK" / "(CLK)"
            if cp in pins and nl.clock is None:
                nl.clock = pins[cp]
    # output ports driven through an alias to an input / constant keep the alias; unconnected output pins get fresh nets
    for c in nl.cells:
        for p in lib.cells[c.type].output_pins:
            c.pins.setdefault(p, nl.fresh_net())
    return nl
