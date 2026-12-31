"""
liberty.py -- parser for a practical subset of the Liberty (.lib) format + NLDM delay tables + function parsing.

Supported: library/cell/pin/timing/ff groups; area, cell_leakage_power, capacitance, direction, function,
related_pin, timing_sense, timing_type, cell_rise/cell_fall/rise_transition/fall_transition,
rise_constraint/fall_constraint (setup/hold), ff_bank and its buses, ICG roles, threshold voltage group metadata,
lu_table_template indices (inline index_1/index_2 are used).
NOT supported: CCS/ECSM models, power tables, general bus pins, `when` conditional arcs (the first arc
per related_pin is used), voltage/temperature scaling.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


class LibertyError(Exception):
    pass


# ---------------------------------------------------------------------------- generic group parser
@dataclass
class Group:
    kind: str
    args: List[str]
    attrs: Dict[str, str] = field(default_factory=dict)
    children: List["Group"] = field(default_factory=list)


_TOK = re.compile(r'\s+|/\*.*?\*/|//[^\n]*|\\\n|("(?:[^"\\]|\\.)*")|(!?[A-Za-z_][\w.$\[\]]*|[-+]?\d[\w.eE+-]*)|([{}();:,])', re.DOTALL)


_NO_SEMI = re.compile(r'(?m)^([ \t]*[A-Za-z_]\w*[ \t]*:[ \t]*[^;{}\n\\]*?[A-Za-z0-9_.")][ \t]*)\r?$')


def _tokens(text: str) -> List[str]:
    text = _NO_SEMI.sub(r'\1;', text)             # some libraries (ASAP7) omit the ';' after simple attributes
    out, pos = [], 0
    while pos < len(text):
        m = _TOK.match(text, pos)
        if not m:
            raise LibertyError(f"unexpected character {text[pos]!r} at offset {pos}")
        pos = m.end()
        tok = m.group(1) or m.group(2) or m.group(3)
        if tok is not None:
            out.append(tok)
    return out


def parse_liberty_text(text: str) -> Group:
    toks = _tokens(text)
    i = 0

    def val(t: str) -> str:
        return t[1:-1] if t.startswith('"') else t

    def parse_group(kind: str) -> Group:
        nonlocal i
        # at '(' after kind
        i += 1
        args = []
        while toks[i] != ")":
            if toks[i] != ",":
                args.append(val(toks[i]))
            i += 1
        i += 1                                   # ')'
        g = Group(kind, args)
        if i < len(toks) and toks[i] == "{":
            i += 1
            while toks[i] != "}":
                parse_stmt(g)
            i += 1
        elif i < len(toks) and toks[i] == ";":
            i += 1
        return g

    def parse_stmt(parent: Group):
        nonlocal i
        name = toks[i]
        i += 1
        if toks[i] == ":":
            i += 1
            v = val(toks[i])
            i += 1
            # values like  1.0 ns  or  a b c are not expected; consume until ';'
            while toks[i] != ";":
                v += " " + val(toks[i])
                i += 1
            i += 1
            parent.attrs[name] = v
        elif toks[i] == "(":
            g = parse_group(name)
            if g.children or (i > 0 and toks[i - 1] == "}"):
                parent.children.append(g)
            else:
                # complex attribute: name (a, b, c);   e.g. index_1 ("0.1, 0.2");  values (...);
                parent.children.append(g)
        else:
            raise LibertyError(f"unexpected token {toks[i]!r} after {name!r}")

    root_kind = toks[0]
    i = 1
    root = parse_group(root_kind)
    return root


# ---------------------------------------------------------------------------- function expressions
class _FuncParser:
    def __init__(self, text: str):
        self.toks = re.findall(r"[A-Za-z_]\w*|[()!'&*|+^01]", text.replace(" ", " "))
        self.pos = 0
        self.text = text

    def peek(self):
        return self.toks[self.pos] if self.pos < len(self.toks) else None

    def eat(self):
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def parse(self):
        e = self.or_()
        if self.pos != len(self.toks):
            raise LibertyError(f"cannot parse function '{self.text}'")
        return e

    def or_(self):
        e = self.xor()
        while self.peek() in ("|", "+"):
            self.eat()
            e = ("or", e, self.xor())
        return e

    def xor(self):
        e = self.and_()
        while self.peek() == "^":
            self.eat()
            e = ("xor", e, self.and_())
        return e

    def and_(self):
        e = self.unary()
        while self.peek() in ("&", "*") or (self.peek() is not None and self.peek() not in ("|", "+", "^", ")")):
            if self.peek() in ("&", "*"):
                self.eat()
            e = ("and", e, self.unary())
        return e

    def unary(self):
        if self.peek() == "!":
            self.eat()
            return ("not", self.unary())
        e = self.atom()
        while self.peek() == "'":
            self.eat()
            e = ("not", e)
        return e

    def atom(self):
        t = self.eat()
        if t == "(":
            e = self.or_()
            if self.eat() != ")":
                raise LibertyError(f"unbalanced parentheses in '{self.text}'")
            return e
        if t in ("0", "1"):
            return ("const", int(t))
        return ("pin", t)


def eval_function(expr, env: Dict[str, int], mask: int = 1) -> int:
    k = expr[0]
    if k == "const":
        return mask if expr[1] else 0
    if k == "pin":
        return env[expr[1]]
    if k == "not":
        return eval_function(expr[1], env, mask) ^ mask
    a, b = eval_function(expr[1], env, mask), eval_function(expr[2], env, mask)
    return a & b if k == "and" else a | b if k == "or" else a ^ b


# ---------------------------------------------------------------------------- data model
@dataclass
class Table:
    idx1: List[float]           # input slew (or constrained-pin slew)
    idx2: List[float]           # output load (or related-pin slew)
    values: List[List[float]]

    def lookup(self, x: float, y: float) -> float:
        """Bilinear interpolation over (idx1=x, idx2=y); clamped below the first index, linearly EXTRAPOLATED above the last one (as OpenSTA
        does: a slow corner / long chain can push slews past the table, and clamping made the in-repo STA optimistic there)."""
        def seg(axis, v):
            if len(axis) == 1:
                return 0, 0, 0.0
            if v <= axis[0]:
                return 0, 1, 0.0
            if v >= axis[-1]:
                return len(axis) - 2, len(axis) - 1, (v - axis[-2]) / (axis[-1] - axis[-2])
            for k in range(len(axis) - 1):
                if axis[k] <= v <= axis[k + 1]:
                    return k, k + 1, (v - axis[k]) / (axis[k + 1] - axis[k])
            return 0, 1, 0.0
        i0, i1, tx = seg(self.idx1, x)
        j0, j1, ty = seg(self.idx2, y)
        v = self.values
        a = v[i0][j0] * (1 - ty) + v[i0][j1] * ty
        b = v[i1][j0] * (1 - ty) + v[i1][j1] * ty
        return a * (1 - tx) + b * tx


@dataclass
class TimingArc:
    related_pin: str
    sense: str = "non_unate"
    timing_type: str = "combinational"
    tables: Dict[str, Table] = field(default_factory=dict)


@dataclass
class Pin:
    name: str
    direction: str
    capacitance: float = 0.0
    function: Optional[str] = None
    expr: Optional[tuple] = None
    arcs: List[TimingArc] = field(default_factory=list)
    max_capacitance: Optional[float] = None
    max_transition: Optional[float] = None


@dataclass
class LibCell:
    name: str
    area: float
    leakage: float = 0.0
    pins: Dict[str, Pin] = field(default_factory=dict)
    is_ff: bool = False
    ff_next_state: Optional[str] = None
    ff_clocked_on: Optional[str] = None
    sequential: Tuple[Tuple[Tuple[str, ...], Dict[str, str]], ...] = ()
    ff_bank: Optional[Tuple[Tuple[str, ...], Dict[str, str]]] = None
    clock_gate: Optional[Tuple[str, str, str]] = None
    scan_clock_gate: Optional[Tuple[str, str, str, str]] = None
    vt_group: str = ""
    bus_orders: Dict[str, Tuple[int, ...]] = field(default_factory=dict)
    latch: Optional[Tuple[Tuple[str, ...], Dict[str, str]]] = None
    cryo_min_voltage: Optional[float] = None
    cryo_stack: Optional[int] = None

    @property
    def input_pins(self) -> List[str]:
        return [n for n, p in self.pins.items() if p.direction == "input"]

    @property
    def output_pins(self) -> List[str]:
        return [n for n, p in self.pins.items() if p.direction == "output"]

    def truth_table(self, order: Optional[List[str]] = None) -> int:
        """Truth table of the (single) combinational output over the given input pin order."""
        order = order or self.input_pins
        out = self.pins[self.output_pins[0]]
        n = len(order)
        tt = 0
        for p in range(1 << n):
            env = {pin: (p >> i) & 1 for i, pin in enumerate(order)}
            if eval_function(out.expr, env) & 1:
                tt |= 1 << p
        return tt


@dataclass
class Library:
    name: str
    time_unit: str = "1ns"
    cap_unit: str = "1pf"
    leakage_unit: str = "1nw"
    voltage: float = 1.0
    cells: Dict[str, LibCell] = field(default_factory=dict)
    wire_loads: Dict[str, dict] = field(default_factory=dict)      # name -> {cap, slope, fanout_length{n: len}}
    default_wire_load: Optional[str] = None
    source_time_unit: str = "1ns"                                   # units of the file before normalisation to ns / pF
    source_cap_unit: str = "1pF"
    temperature: Optional[float] = None  # Liberty PVT value as written (normally Celsius)
    operating_corner: Optional[str] = None
    operating_conditions: Dict[str, Tuple[Optional[float], Optional[float]]] = field(default_factory=dict)
    cryo_wire_scale: Optional[Tuple[float, float]] = None  # relative to room-temperature C, R
    default_max_capacitance: Optional[float] = None
    default_max_transition: Optional[float] = None

    def without(self, patterns) -> "Library":
        """Copy of this library with cells matching any fnmatch pattern removed (a 'dont_use' list)."""
        import fnmatch
        import copy
        lib = copy.copy(self)
        lib.cells = {n: c for n, c in self.cells.items() if not any(fnmatch.fnmatch(n, p) for p in patterns or [])}
        return lib

    def combinational_cells(self) -> List[LibCell]:
        out = []
        for c in self.cells.values():
            if c.is_ff or c.ff_bank or c.clock_gate or c.scan_clock_gate or not c.output_pins or c.pins[c.output_pins[0]].expr is None:
                continue
            try:                      # latches / state cells reference internal state (e.g. IQ) -> not combinational
                c.truth_table(c.input_pins)
            except KeyError:
                continue
            out.append(c)
        return out

    def ff_cells(self) -> List[LibCell]:
        return [c for c in self.cells.values() if c.is_ff and len(c.sequential) <= 1]


def _floats(s: str) -> List[float]:
    return [float(x) for x in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", s)]


def _table(g: Group) -> Table:
    i1 = i2 = None
    rows: List[List[float]] = []
    for ch in g.children:
        if ch.kind == "index_1":
            i1 = _floats(" ".join(ch.args))
        elif ch.kind == "index_2":
            i2 = _floats(" ".join(ch.args))
        elif ch.kind == "values":
            rows = [_floats(a) for a in ch.args]
    if i1 is None:
        i1 = [0.0]
    if i2 is None:
        i2 = [0.0]
    if len(rows) == 1 and len(i1) > 1 and len(rows[0]) == len(i1) * len(i2):
        flat = rows[0]
        rows = [flat[k * len(i2):(k + 1) * len(i2)] for k in range(len(i1))]
    if len(rows) != len(i1) or any(len(r) != len(i2) for r in rows):
        raise LibertyError("NLDM table dimensions do not match index_1 x index_2")
    return Table(i1, i2, rows)


def parse_liberty(text: str) -> Library:
    root = parse_liberty_text(text)
    if root.kind != "library":
        raise LibertyError("not a Liberty file (no top-level library group)")
    lib = Library(root.args[0] if root.args else "lib")
    lib.time_unit = root.attrs.get("time_unit", lib.time_unit).replace('"', "")
    lib.leakage_unit = root.attrs.get("leakage_power_unit", lib.leakage_unit)
    lib.voltage = float(root.attrs.get("nom_voltage", 1.0))
    for key in ("default_max_capacitance", "default_max_transition"):
        if key in root.attrs:
            setattr(lib, key, float(root.attrs[key]))
    nominal_temp = root.attrs.get("nom_temperature", root.attrs.get("temperature"))
    lib.temperature = float(nominal_temp) if nominal_temp is not None else None
    for corner in (g for g in root.children if g.kind == "operating_conditions" and g.args):
        lib.operating_conditions[corner.args[0]] = tuple(
            float(corner.attrs[k]) if k in corner.attrs else None for k in ("temperature", "voltage")
        )
    lib.operating_corner = root.attrs.get("default_operating_conditions")
    wire_cap = root.attrs.get("cryo_wire_cap_scale")
    wire_res = root.attrs.get("cryo_wire_resistance_scale")
    if wire_cap is not None or wire_res is not None:
        lib.cryo_wire_scale = (float(wire_cap or 1), float(wire_res or 1))
    bus_types = {g.args[0]: g.attrs for g in root.children if g.kind == "type" and g.args}
    clock_first = {g.args[0] for g in root.children if g.kind == "lu_table_template" and g.args
                   and g.attrs.get("variable_1") == "related_pin_transition"}
    for ch in root.children:
        if ch.kind != "cell":
            continue
        cell = LibCell(ch.args[0], float(ch.attrs.get("area", 0.0)), float(ch.attrs.get("cell_leakage_power", 0.0)))
        cell.vt_group = ch.attrs.get("threshold_voltage_group", "")
        if "cryo_min_voltage" in ch.attrs:
            cell.cryo_min_voltage = float(ch.attrs["cryo_min_voltage"])
        if "cryo_stack_depth" in ch.attrs:
            cell.cryo_stack = int(ch.attrs["cryo_stack_depth"])
        cell.sequential = tuple((tuple(g.args), g.attrs) for g in ch.children if g.kind == "ff")
        latches = [g for g in ch.children if g.kind == "latch"]
        if len(latches) == 1:
            cell.latch = (tuple(latches[0].args), latches[0].attrs)
        bank = next((g for g in ch.children if g.kind == "ff_bank"), None)
        if bank:
            cell.ff_bank = (tuple(bank.args), bank.attrs)
        pin_groups = list(ch.children)
        # Keep the small flat representation used by the timing code. Expand only bank buses.
        if bank:
            for bus in (g for g in ch.children if g.kind == "bus" and g.args):
                bounds = bus_types.get(bus.attrs.get("bus_type"), {})
                if "bit_from" not in bounds or "bit_to" not in bounds:
                    continue
                start, end = int(bounds["bit_from"]), int(bounds["bit_to"])
                step = 1 if end >= start else -1
                order = tuple(range(start, end + step, step))
                cell.bus_orders[bus.args[0]] = order
                overrides = {g.args[0]: g for g in bus.children if g.kind == "pin" and g.args}
                for bit in order:
                    name = f"{bus.args[0]}[{bit}]"
                    attrs = bus.attrs.copy()
                    children = [g for g in bus.children if g.kind == "timing"]
                    if name in overrides:
                        attrs.update(overrides[name].attrs)
                        children += overrides[name].children
                    pin_groups.append(Group("pin", [name], attrs, children))
        gate_roles = {}
        for sub in pin_groups:
            if sub.kind == "ff":
                cell.is_ff = True
                cell.ff_next_state = sub.attrs.get("next_state")
                cell.ff_clocked_on = sub.attrs.get("clocked_on")
            elif sub.kind == "pin":
                pin = Pin(sub.args[0], sub.attrs.get("direction", "input"), float(sub.attrs.get("capacitance", 0.0)))
                for key in ("max_capacitance", "max_transition"):
                    if key in sub.attrs:
                        setattr(pin, key, float(sub.attrs[key]))
                for role in ("clock", "enable", "out", "test"):
                    if sub.attrs.get(f"clock_gate_{role}_pin") == "true":
                        gate_roles[role] = pin.name
                fn = sub.attrs.get("function")
                if fn:
                    pin.function = fn
                    pin.expr = _FuncParser(fn).parse()
                for t in sub.children:
                    if t.kind != "timing":
                        continue
                    arc = TimingArc(t.attrs.get("related_pin", "").strip('"'), t.attrs.get("timing_sense", "non_unate"),
                                    t.attrs.get("timing_type", "combinational"))
                    for tab in t.children:
                        if tab.kind in ("cell_rise", "cell_fall", "rise_transition", "fall_transition",
                                        "rise_constraint", "fall_constraint"):
                            table = _table(tab)
                            if arc.timing_type.startswith("hold_") and tab.kind.endswith("_constraint") and (
                                tab.args and tab.args[0] in clock_first
                            ):
                                table = Table(table.idx2, table.idx1, [list(row) for row in zip(*table.values)])
                            arc.tables[tab.kind] = table
                    pin.arcs.append(arc)
                cell.pins[pin.name] = pin
        style = ch.attrs.get("clock_gating_integrated_cell")
        if style == "latch_posedge" and {"clock", "enable", "out"} == gate_roles.keys():
            cell.clock_gate = tuple(gate_roles[role] for role in ("clock", "enable", "out"))
        if style == "latch_posedge_precontrol" and {"clock", "enable", "out", "test"} == gate_roles.keys():
            cell.scan_clock_gate = tuple(gate_roles[role] for role in ("clock", "enable", "out", "test"))
        lib.cells[cell.name] = cell
    _normalize_units(lib, root)
    return lib


_TIME_UNITS = {"s": 1e9, "ms": 1e6, "us": 1e3, "ns": 1.0, "ps": 1e-3, "fs": 1e-6}
_CAP_UNITS = {"f": 1e12, "pf": 1.0, "ff": 1e-3, "af": 1e-6}


def _unit_scale(spec: str, table: dict, default: float) -> float:
    """'1ps' / '100ps' / '0.1ns' -> multiplier to nanoseconds (or picofarads)."""
    m = re.match(r"\s*\"?\s*([\d.eE+-]*)\s*([a-zA-Z]+)\s*\"?\s*$", spec or "")
    if not m or m.group(2).lower() not in table:
        return default
    return (float(m.group(1)) if m.group(1) else 1.0) * table[m.group(2).lower()]


def _normalize_units(lib: Library, root: Group) -> None:
    """Everything downstream (STA, power, mapper delay model) assumes ns / pF. ASAP7 is ps / fF (and some libraries use 100ps or
    1e-12 style capacitive units), so scale times and capacitances once, at parse time. Delay/transition tables: index_1 = time,
    index_2 = capacitance, values = time; constraint tables: both axes and values are times."""
    ts = _unit_scale(root.attrs.get("time_unit", "1ns"), _TIME_UNITS, 1.0)
    cs = 1.0
    for ch in root.children:
        if ch.kind in ("capacitive_load_unit", "capacitance_load_unit") and len(ch.args) >= 2:
            try:
                cs = float(ch.args[0].strip('" ')) * _CAP_UNITS.get(ch.args[1].strip('" ').lower(), 1.0)
            except ValueError:
                cs = 1.0
    lib.source_time_unit, lib.source_cap_unit = lib.time_unit, f"{cs:g}pF"
    if ts == 1.0 and cs == 1.0:
        return
    if lib.default_max_capacitance is not None:
        lib.default_max_capacitance *= cs
    if lib.default_max_transition is not None:
        lib.default_max_transition *= ts
    for c in lib.cells.values():
        for pin in c.pins.values():
            pin.capacitance *= cs
            if pin.max_capacitance is not None:
                pin.max_capacitance *= cs
            if pin.max_transition is not None:
                pin.max_transition *= ts
            for arc in pin.arcs:
                for kind, t in arc.tables.items():
                    constraint = kind.endswith("_constraint")
                    t.idx1 = [x * ts for x in t.idx1]
                    t.idx2 = [x * (ts if constraint else cs) for x in t.idx2]
                    t.values = [[x * ts for x in row] for row in t.values]
    lib.time_unit, lib.cap_unit = "1ns", "1pf"


def load_liberty(path) -> Library:
    from pathlib import Path
    text = Path(path).read_text()
    lib = parse_liberty(text)
    lib.wire_loads, lib.default_wire_load = parse_wire_loads(text)
    return lib


def parse_wire_loads(text: str):
    """Liberty wire_load("name") { capacitance; slope; fanout_length(n, len); } tables -> ({name: {...}}, default_wire_load)."""
    import re
    out = {}
    for m in re.finditer(r'wire_load\s*\(\s*"?([^")\s]+)"?\s*\)\s*\{(.*?)\}', text, re.S):
        body = m.group(2)
        cap = re.search(r"\bcapacitance\s*:\s*([\d.eE+-]+)", body)
        slope = re.search(r"\bslope\s*:\s*([\d.eE+-]+)", body)
        fl = {int(a): float(b) for a, b in re.findall(r"fanout_length\(\s*(\d+)\s*,\s*([\d.eE+-]+)\s*\)", body)}
        if cap and fl:
            out[m.group(1)] = {"cap": float(cap.group(1)), "slope": float(slope.group(1)) if slope else 0.0, "fanout_length": fl}
    d = re.search(r'default_wire_load\s*:\s*"?([^";\s]+)"?', text)
    return out, (d.group(1) if d else None)
