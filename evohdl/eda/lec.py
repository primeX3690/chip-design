"""
lec.py -- independent logic-equivalence check of a mapped netlist against the RTL using *Yosys' own* equivalence engine
(`equiv_make` / `equiv_simple` / `equiv_induct` / `equiv_status -assert`), as a second opinion beside the in-repo SAT checker.

Cell models are generated straight from the Liberty `function` strings, so no PDK Verilog models are needed. The netlist is
re-written with real bus ports (a[3:0], not a_3_) so port names match the RTL. Combinational designs only (flop matching
by name is not attempted: sequential designs return status "unsupported").
"""
from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from evohdl.eda.liberty import Library
from evohdl.eda.netlist import CONST0, CONST1, Netlist


def _expr_v(e) -> str:
    k = e[0]
    if k == "const":
        return "1'b1" if e[1] else "1'b0"
    if k == "pin":
        return e[1]
    if k == "not":
        return f"(~{_expr_v(e[1])})"
    op = {"and": "&", "or": "|", "xor": "^"}[k]
    return f"({_expr_v(e[1])} {op} {_expr_v(e[2])})"


def cell_models(nl: Netlist, lib: Library) -> str:
    out: List[str] = []
    for t in sorted({c.type for c in nl.cells}):
        lc = lib.cells[t]
        if lc.is_ff:
            raise ValueError("sequential cell in netlist")
        ports = list(lc.input_pins) + list(lc.output_pins)
        out.append(f"module {t} ({', '.join(ports)});")
        out += [f"  input {p};" for p in lc.input_pins] + [f"  output {p};" for p in lc.output_pins]
        for p in lc.output_pins:
            out.append(f"  assign {p} = {_expr_v(lc.pins[p].expr)};")
        out.append("endmodule")
    return "\n".join(out) + "\n"


_BIT = re.compile(r"^(.+)\[(\d+)\]$")


def instance_verilog(cell, ref, definition):
    pins, buses = {}, {}
    for pin, net in cell.pins.items():
        bit = _BIT.fullmatch(pin)
        if bit:
            buses.setdefault(bit[1], {})[int(bit[2])] = ref(net)
        else:
            pins[pin] = ref(net)
    for bus, bits in buses.items():
        orders = getattr(definition, "bus_orders", {})
        order = orders.get(bus, sorted(bits, reverse=True))
        pins[bus] = "{" + ", ".join(bits[i] for i in order) + "}"
    prefix = ""
    if cell.attributes:
        prefix = "(* " + ", ".join(f'{a} = 1' for a in cell.attributes) + " *) "
    name = cell.name if re.fullmatch(r"[A-Za-z_][\w$]*", cell.name, re.ASCII) else "\\" + cell.name + " "
    return f"  {prefix}{cell.type} {name} ({', '.join(f'.{p}({n})' for p, n in pins.items())});"


def bus_verilog(nl: Netlist, lib: Library, *, scalar_ports: bool = False, net_names=None) -> str:
    """Netlist -> Verilog with bus ports reconstructed (a[3:0]) and legal internal names."""
    def group(names: List[str]) -> Dict[str, List[int]]:
        g: Dict[str, List[int]] = {}
        for n in names:
            m = None if scalar_ports else _BIT.match(n)
            g.setdefault(m.group(1) if m else n, []).append(int(m.group(2)) if m else -1)
        return g

    gi, go = group(nl.inputs), group(nl.outputs)
    def port(n):
        return n if re.fullmatch(r"[A-Za-z_][\w$]*", n, re.ASCII) else "\\" + n + " "

    ports = [port(n) for n in list(gi) + list(go)]
    lines = [f"module {re.sub(r'[^A-Za-z0-9_]', '_', nl.name)} ({', '.join(ports)});"]
    for kind, g in (("input", gi), ("output", go)):
        for base, bits in g.items():
            lines.append(f"  {kind} [{max(bits)}:{min(bits)}] {port(base)};" if bits != [-1] else f"  {kind} {port(base)};")
    port_bits = set(nl.inputs) | set(nl.outputs)
    names: Dict[str, str] = {}

    def ref(n: str) -> str:
        if n in (CONST0, CONST1):
            return n
        if n in port_bits:
            bit = None if scalar_ports else _BIT.match(n)
            return f"{port(bit[1])}[{bit[2]}]" if bit else port(n)
        if n not in names:
            names[n] = "w%d" % len(names)
        return names[n]

    for c in nl.cells:
        for p in c.pins.values():
            ref(p)
    lines += [f"  wire {v};" for v in names.values()]
    for c in nl.cells:
        lines.append(instance_verilog(c, ref, lib.cells[c.type]))
    for o in nl.outputs:
        if nl.aliases.get(o, o) != o:
            lines.append(f"  assign {ref(o)} = {ref(nl.aliases[o])};")
    lines.append("endmodule")
    lines.extend(getattr(nl, "macro_verilog", {}).values())
    if net_names is not None:
        net_names.update(names)
        net_names.update((p, p) for p in port_bits)
    return "\n".join(lines) + "\n"


def yosys_lec(rtl_files: List[str], top: str, nl: Netlist, lib: Library, timeout: int = 300, yosys: str = "yosys",
              *, scalar_ports: bool = False) -> Tuple[str, str]:
    """Returns (status, log_tail); status in {"EQUIVALENT", "NOT_EQUIVALENT", "UNKNOWN", "unsupported"}."""
    try:
        models = cell_models(nl, lib)
    except ValueError:
        return "unsupported", "sequential netlist: Yosys equiv bridge covers combinational designs only"
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        (td / "gate.v").write_text(models + bus_verilog(nl, lib, scalar_ports=scalar_ports))
        reads = "\n".join(f"read_verilog -sv {f}" for f in rtl_files)
        script = f"""{reads}
hierarchy -top {top}
proc; flatten; opt_clean
design -stash gold
read_verilog {td / 'gate.v'}
hierarchy -top {top}
proc; flatten; opt_clean
design -stash gate
design -copy-from gold -as gold {top}
design -copy-from gate -as gate {top}
equiv_make gold gate equiv
hierarchy -top equiv
equiv_simple
equiv_induct
equiv_status -assert
"""
        (td / "s.ys").write_text(script)
        try:
            r = subprocess.run([yosys, "-q", "-s", str(td / "s.ys")], capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return "UNKNOWN", "timeout"
        log = (r.stdout + r.stderr)[-600:]
        if r.returncode == 0:
            return "EQUIVALENT", log
        return ("NOT_EQUIVALENT" if "unproven" in log or "Found" in log else "UNKNOWN"), log
