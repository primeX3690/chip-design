"""Opt-in protection of the mapped netlist, with a functional-mode SAT check."""
from __future__ import annotations

import ctypes as C
import random
from array import array
from collections import deque
from dataclasses import dataclass, field, replace
from functools import reduce

from evohdl.eda import native
from evohdl.eda.aig import Aig, FALSE, TRUE
from evohdl.eda.cec import combinational_equiv
from evohdl.eda.netlist import CONST0, CONST1, NCell
from evohdl.eda.opt import _build_tt
from evohdl.eda.power_opt import PROTECT_CLOCK, _bank_layout, _names, _plain_ff, cycle_view


@dataclass(frozen=True)
class DefenseOptions:
    tmr: bool = False
    registers: tuple[str, ...] = ()
    key_bits: int = 0
    secret: int = field(default=0, repr=False)
    safe_fsm: bool = False
    state: tuple[str, ...] = ()
    lockstep: bool = False
    sca: bool = False
    sca_modules: tuple[str, ...] = ()
    set_delay_cell: str | None = None
    set_guard_cell: str | None = None
    set_ports: tuple[str, ...] = ()
    set_raw_delay_ps: float = 0.0


def _kernel(name, restype, *argtypes):
    lib = native.load()
    fn = getattr(lib, name, None) if lib else None
    if fn is None:
        raise ValueError("Batch C requires the current native kernel (make -C native -j2)")
    fn.argtypes, fn.restype = argtypes, restype
    return fn


def _buffer(values, kind):
    return (kind * len(values)).from_buffer(values)


def _boundary(cell):
    return cell.is_ff or cell.clock_gate or cell.scan_clock_gate


def _ordered(nl, lib):
    """Iterative topological order of combinational cells between state cuts."""
    cells = [c for c in nl.cells if not _boundary(lib.cells[c.type])]
    driver = {c.pins[p]: i for i, c in enumerate(cells) for p in lib.cells[c.type].output_pins}
    pending = array('I', [0]) * len(cells)
    ends = array('I', [0]) * (len(cells) + 1)
    sources = array('i')
    for i, c in enumerate(cells):
        for p in lib.cells[c.type].input_pins:
            src = driver.get(nl.resolve(c.pins[p]), -1)
            sources.append(src)
            if src >= 0:
                pending[i] += 1
                ends[src + 1] += 1
    for i in range(len(cells)):
        ends[i + 1] += ends[i]
    uses = array('I', [0]) * ends[-1]
    cursor = ends[:-1]
    at = 0
    for i, c in enumerate(cells):
        for _ in lib.cells[c.type].input_pins:
            src = sources[at]
            at += 1
            if src >= 0:
                uses[cursor[src]] = i
                cursor[src] += 1
    queue = deque(i for i, count in enumerate(pending) if count == 0)
    ordered = []
    while queue:
        i = queue.popleft()
        ordered.append(cells[i])
        for j in range(ends[i], ends[i + 1]):
            sink = uses[j]
            pending[sink] -= 1
            if pending[sink] == 0:
                queue.append(sink)
    if len(ordered) != len(cells):
        raise ValueError("combinational cycle in Batch C input netlist")
    return ordered


class _Edit:
    def __init__(self, nl, lib):
        self.nl = replace(nl, cells=[replace(c, pins=c.pins.copy()) for c in nl.cells],
                          inputs=nl.inputs.copy(), outputs=nl.outputs.copy(), aliases=nl.aliases.copy())
        self.lib = lib
        self.names = _names(self.nl)
        self.models = {}
        self.equal = {}
        self.parity = {}
        self.checks = []
        self.zero = []
        self.parity_next = []
        self.tmr_lanes = []
        self.lock_sites = {}
        for cell in sorted(lib.combinational_cells(), key=lambda c: (c.area, c.name)):
            n = len(cell.input_pins)
            if n in (1, 2) and cell.latch is None:
                self.models.setdefault((n, cell.truth_table()), cell)

    def gate(self, tt, *inputs, output=None):
        model = self.models.get((len(inputs), tt))
        if model is None:
            raise ValueError(f"Batch C needs a characterized {len(inputs)}-input cell for truth table 0x{tt:x}")
        out = output if output is not None else next(self.names)
        pins = dict(zip(model.input_pins, inputs))
        pins[model.output_pins[0]] = out
        self.nl.cells.append(NCell(next(self.names), model.name, pins, PROTECT_CLOCK))
        return out

    def tree(self, tt, nets):
        nets = list(nets)
        if not nets:
            return CONST0
        while len(nets) > 1:
            nets = [self.gate(tt, a, b) for a, b in zip(nets[::2], nets[1::2])] + (nets[-1:] if len(nets) % 2 else [])
        return nets[0]

    def public(self, name, source, *, must_be_zero=True):
        if any(n == name or n.startswith(name + "[") for n in self.nl.inputs + self.nl.outputs) or name in self.nl.drivers(self.lib):
            raise ValueError(f"Batch C port {name!r} conflicts with the circuit")
        self.nl.outputs.append(name)
        self.nl.aliases[name] = source
        if must_be_zero:
            self.zero.append(source)


def _tmr(edit, selected):
    rows = (C.c_uint8 * 24)()
    _kernel("evo_tmr_gates", None, C.POINTER(C.c_uint8))(rows)
    nl, lib = edit.nl, edit.lib
    selected = set(selected)
    errors, protected = [], []
    for c in list(nl.cells):
        model = lib.cells[c.type]
        if not model.is_ff or model.output_pins != ["Q"] or not {"D", "CLK"} <= c.pins.keys():
            continue
        q = c.pins["Q"]
        if selected and q not in selected:
            continue
        if c.attributes and "scan_enable" not in c.pins.values():
            continue
        protected.append(q)
        c.pins["Q"] = next(edit.names)
        c.attributes = tuple(dict.fromkeys(c.attributes + PROTECT_CLOCK))
        nets = [c.pins["Q"]]
        edit.equal[nets[0]] = q
        for _ in range(2):
            q_lane = next(edit.names)
            copy = replace(c, name=next(edit.names), pins={**c.pins, "Q": q_lane})
            nl.cells.append(copy)
            nets.append(q_lane)
            edit.equal[q_lane] = q
            edit.checks.extend((c.pins[p], copy.pins[p]) for p in model.input_pins)
        edit.tmr_lanes.extend(nets)
        for i in range(0, len(rows), 3):
            kind, a, b = rows[i:i + 3]
            nets.append(edit.gate(kind, nets[a], nets[b], output=q if i == 12 else None))
        errors.append(nets[-1])
    if selected.difference(protected):
        raise ValueError(f"unsupported TMR registers: {', '.join(sorted(selected.difference(protected)))}")
    if not protected:
        raise ValueError("TMR needs at least one compatible scalar register")
    edit.public("tmr_scrub_err", edit.tree(0xe, errors))
    return protected


def _safe_fsm(edit, state):
    by_q = {c.pins["Q"]: c for c in edit.nl.cells if _plain_ff(edit.lib.cells[c.type])}
    state = tuple(state) or tuple(q for q in by_q if q == "state" or q.startswith("state["))
    if not 1 <= len(state) <= 64 or len(set(state)) != len(state) or not set(state) <= by_q.keys():
        raise ValueError("--safe-fsm needs 1–64 distinct scalar state bits (use --fsm-state for named bits)")
    flops = [by_q[q] for q in state]
    clock = edit.nl.clock
    if not clock or any(c.attributes or edit.nl.resolve(c.pins["CLK"]) != clock for c in flops):
        raise ValueError("--safe-fsm needs unprotected plain flip-flops on the primary clock")
    masks = (C.c_uint64 * 7)()
    count = _kernel("evo_fsm_parity", C.c_int, C.c_int, C.POINTER(C.c_uint64))(len(state), masks)
    groups = [[i for i in range(len(state)) if mask & (1 << i)] for mask in masks[:count]]
    syndrome, parity_qs = [], []
    for group in groups:
        inputs = tuple(state[i] for i in group)
        q = next(edit.names)
        edit.parity[q] = inputs
        syndrome.append(edit.gate(0x6, q, edit.tree(0x6, inputs)))
        parity_qs.append(q)
    bad = edit.tree(0xe, syndrome)
    run = edit.gate(0x1, bad)
    for c in flops:
        c.pins["D"] = edit.gate(0x8, c.pins["D"], run)
        c.attributes = PROTECT_CLOCK
    for group, q in zip(groups, parity_qs):
        ds = tuple(flops[i].pins["D"] for i in group)
        d = edit.tree(0x6, ds)
        edit.nl.cells.append(NCell(next(edit.names), flops[0].type, {"D": d, "Q": q, "CLK": clock}, PROTECT_CLOCK))
        edit.parity_next.append((d, ds))
    edit.public("fsm_illegal_state", bad)
    return state


def _lockstep(edit, functional_outputs):
    nl, lib = edit.nl, edit.lib
    cells = list(nl.cells)
    shadow = {c.pins[p]: next(edit.names) for c in cells for p in lib.cells[c.type].output_pins}
    pairs = [(nl.resolve(out), shadow.get(nl.resolve(out), nl.resolve(out))) for out in functional_outputs]
    registers = 0
    for c in cells:
        model = lib.cells[c.type]
        c.attributes = tuple(dict.fromkeys(c.attributes + PROTECT_CLOCK))
        inputs = {p: shadow.get(nl.resolve(c.pins[p]), nl.resolve(c.pins[p])) for p in model.input_pins}
        outputs = {p: shadow[c.pins[p]] for p in model.output_pins}
        nl.cells.append(replace(c, name=next(edit.names), pins={**inputs, **outputs}, attributes=PROTECT_CLOCK))
        if _boundary(model):
            registers += int(model.is_ff)
            for p, q in outputs.items():
                original = c.pins[p]
                if original in edit.parity:
                    edit.parity[q] = edit.parity[original]
                else:
                    edit.equal[q] = edit.equal.get(original, original)
                if model.is_ff:
                    pairs.append((original, q))
            edit.checks.extend((c.pins[p], n) for p, n in inputs.items())
    if not registers:
        raise ValueError("--lockstep needs a sequential design")
    edit.public("lockstep_fault", edit.tree(0xe, (edit.gate(0x6, a, b) for a, b in pairs if a != b)))
    return registers


def _observable_rank(edit, shortlist, outputs, scan, select_count):
    """Choose sites with complementary responses over outputs and state cuts."""
    nl, lib = edit.nl, edit.lib
    fixed = {scan["scan_enable"]: False} if scan else {}
    if scan:
        fixed.update({chain["scan_in"]: False for chain in scan["chains"]})
    boundary = (c.pins[p] for c in nl.cells if _boundary(lib.cells[c.type]) for p in lib.cells[c.type].output_pins)
    symbolic = list(dict.fromkeys(n for n in [*nl.inputs, *boundary, *edit.equal.values()]
                                 if n not in fixed and n not in edit.equal and n not in edit.parity))
    synthetic = {signal: f"$evo$lock_trial${i}" for i, signal in enumerate(shortlist)}
    state_data = {}
    for c in nl.cells:
        if lib.cells[c.type].is_ff and {"Q", "D"} <= c.pins.keys():
            q = c.pins["Q"]
            if q not in edit.parity:
                state_data.setdefault(edit.equal.get(q, q), c.pins["D"])
    observed = [*outputs, *state_data.values()]
    g = _cut(nl, lib, symbolic + list(synthetic.values()), fixed, edit.equal, edit.parity, observed, flips=synthetic)
    count = 128
    rng = random.Random(131)
    patterns = {n: rng.getrandbits(count) for n in symbolic}
    expected, _, _ = g.simulate(patterns, nbits=count)
    packed = array('Q')
    low = (1 << 64) - 1
    for trial in synthetic.values():
        actual, _, _ = g.simulate({**patterns, trial: (1 << count) - 1}, nbits=count)
        for n, v in actual.items():
            diff = expected[n] ^ v
            packed.extend((diff & low, diff >> 64))
    selection = (C.c_int * select_count)()
    choose = _kernel("evo_lock_select", C.c_int, C.c_int, C.c_int, C.c_int, C.c_int,
                     C.POINTER(C.c_uint64), C.POINTER(C.c_int))
    if choose(len(shortlist), 2 * len(outputs), 2 * len(observed), select_count, _buffer(packed, C.c_uint64), selection):
        raise ValueError("Batch C lock-site selection failed")
    return [shortlist[i] for i in selection]


def _split_output_ports(edit, outputs):
    """Separate physical output ports from internal uses of their raw drivers."""
    nl, lib = edit.nl, edit.lib
    drivers = nl.drivers(lib)
    aliases = {n: nl.resolve(n) for n in nl.aliases}
    renamed = {o: next(edit.names) for o in outputs if o in drivers and aliases.get(o, o) == o}

    def raw(n):
        source = aliases.get(n, n)
        return renamed.get(source, source)

    for c in nl.cells:
        model = lib.cells[c.type]
        for p in model.input_pins:
            c.pins[p] = raw(c.pins[p])
        for p in model.output_pins:
            n = c.pins[p]
            if n not in renamed:
                continue
            c.pins[p] = renamed[n]
            if _boundary(model):
                edit.equal[renamed[n]] = edit.equal.pop(n, n)
    nl.aliases = {n: raw(n) for n in aliases}
    edit.checks = [(raw(a), raw(b)) for a, b in edit.checks]
    edit.parity_next = [(raw(d), tuple(raw(p) for p in ds)) for d, ds in edit.parity_next]
    return [raw(o) for o in outputs]


def _lock(edit, count, secret, outputs, scan):
    nl, lib = edit.nl, edit.lib
    if count < 1 or secret < 0 or secret.bit_length() > count or not outputs:
        raise ValueError("invalid Batch C key width or value")
    if any(n == "key_in" or n.startswith("key_in[") for n in nl.inputs + nl.outputs + list(nl.drivers(lib))):
        raise ValueError("Batch C key_in conflicts with the circuit")
    ordered = _ordered(nl, lib)
    signals = {c.pins[lib.cells[c.type].output_pins[0]]: i for i, c in enumerate(ordered)
               if len(lib.cells[c.type].output_pins) == 1}
    sources, offsets = array('i'), array('i', [0])
    for c in ordered:
        sources.extend(signals[n] for p in lib.cells[c.type].input_pins if (n := nl.resolve(c.pins[p])) in signals)
        offsets.append(len(sources))
    weights = array('Q', [0]) * len(ordered)
    primary = array('Q', [0]) * len(ordered)
    critical = set()
    for i, c in enumerate(nl.cells):
        model = lib.cells[c.type]
        if _boundary(model):
            for p in model.input_pins:
                n = signals.get(nl.resolve(c.pins[p]))
                if n is None:
                    continue
                if p == "D" and model.is_ff:
                    weights[n] |= 1 << (i % 64)
                else:
                    critical.add(n)
    visible = {nl.resolve(o) for o in outputs}
    for i, o in enumerate(outputs):
        name = nl.resolve(o)
        if name in signals:
            primary[signals[name]] |= 1 << (i % 64)
    for i in range(len(ordered) - 1, -1, -1):
        if i in critical:
            critical.update(sources[offsets[i]:offsets[i + 1]])
    ip, qp = C.POINTER(C.c_int), C.POINTER(C.c_uint64)
    reach = _kernel("evo_lock_reach", C.c_int, C.c_int, ip, ip, qp)
    for score in (weights, primary):
        if reach(len(ordered), _buffer(offsets, C.c_int), _buffer(sources, C.c_int), _buffer(score, C.c_uint64)):
            raise ValueError("Batch C lock graph is out of dependency order")
    ranked = sorted((i for n, i in signals.items() if n not in visible and (weights[i] or primary[i]) and
                     i not in critical and not ordered[i].attributes),
                    key=lambda i: (-primary[i].bit_count(), -weights[i].bit_count(), i))
    shortlist = ranked[:max(32, min(count * 12, 128))]
    state_rank = sorted(ranked, key=lambda i: (-weights[i].bit_count(), -primary[i].bit_count(), i))
    shortlist = list(dict.fromkeys(shortlist + state_rank[:32]))
    nets = {ordered[i].pins[lib.cells[ordered[i].type].output_pins[0]]: i for i in shortlist}
    internal_count = min(count // 2, len(nets))
    placements = _observable_rank(edit, list(nets), outputs, scan, internal_count) if internal_count else []
    keys = {f"key_in[{bit}]": bool(secret & (1 << bit)) for bit in range(count)}
    nl.inputs.extend(keys)
    key_ports = list(keys)

    def mask(bit, source, *, output=None):
        key = key_ports[bit]
        return edit.gate(0x9 if keys[key] else 0x6, source, key, output=output)

    for bit, old in enumerate(placements):
        i = nets[old]
        c = ordered[i]
        p = lib.cells[c.type].output_pins[0]
        c.pins[p] = next(edit.names)
        mask(bit, c.pins[p], output=old)

    reachable = _key_fanout(nl, lib, keys)
    state_groups = {}
    for c in nl.cells:
        # Protect data at the pin without changing scan, clock, or async controls.
        # Every replica that consumes the same data uses the same masked value.
        if lib.cells[c.type].is_ff and "D" in c.pins:
            state_groups.setdefault(nl.resolve(c.pins["D"]), []).append(c)
    fanout = array('i', (0 if d in reachable else len(sinks) for d, sinks in state_groups.items()))
    output_bits = (C.c_int * max(len(outputs), count - internal_count))()
    state_bits = (C.c_int * len(fanout))()
    plan = _kernel("evo_lock_endpoints", C.c_int, C.c_int, C.c_int, C.c_int, C.c_int, ip, ip, ip)
    if plan(len(outputs), len(fanout), count, internal_count, _buffer(fanout, C.c_int), output_bits, state_bits):
        raise ValueError("Batch C lock endpoint selection failed")

    sources = _split_output_ports(edit, outputs)
    # The split may have renamed a group's data driver. Its current pin is
    # the raw driver for the whole group, even when it also drives a top port.
    for bit, sinks in zip(state_bits, state_groups.values()):
        if bit >= 0:
            data = mask(bit, sinks[0].pins["D"])
            for c in sinks:
                c.pins["D"] = data
    for i, bit in enumerate(output_bits):
        port = i % len(outputs)
        sources[port] = mask(bit, sources[port])
    nl.aliases.update(zip(outputs, sources))
    edit.lock_sites = {"lock_internal_gates": internal_count, "lock_output_gates": len(output_bits),
                       "lock_d_pin_gates": sum(bit >= 0 for bit in state_bits)}
    return keys


def _key_fanout(nl, lib, keys):
    reached = set(keys)
    for c in _ordered(nl, lib):
        model = lib.cells[c.type]
        if any(nl.resolve(c.pins[p]) in reached for p in model.input_pins):
            reached.update(c.pins[p] for p in model.output_pins)
    return reached


def _wddl(edit, modules, conflict_limit):
    nl, lib = edit.nl, edit.lib
    if modules and set(modules) != {nl.name}:
        raise ValueError("--sca-modules must name the combinational block synthesized as the top")
    if any(_boundary(lib.cells[c.type]) for c in nl.cells):
        raise ValueError("--sca-shield requires a combinational top with an explicit evaluation input")
    phase = "sca_eval"
    if phase in nl.inputs + nl.outputs or phase in nl.drivers(lib):
        raise ValueError(f"Batch C port {phase!r} conflicts with the circuit")
    aig = _cut(nl, lib, nl.inputs, {}, {}, {}, nl.outputs)
    nl.cells.clear()
    nl.aliases.clear()
    nl.inputs.append(phase)
    rails = [(CONST0, phase)] + [None] * (aig.size - 1)
    plan = _kernel("evo_wddl_and_pair", C.c_uint16)()

    def rail(lit):
        a, b = rails[lit >> 1]
        return (b, a) if lit & 1 else (a, b)

    for name, lit in aig.inputs:
        rails[lit >> 1] = (edit.gate(0x8, phase, name), edit.gate(0x8, phase, edit.gate(0x1, name)))
    for i in range(1, aig.size):
        if aig.kind[i] == "a":
            a, na = rail(aig.f0[i])
            b, nb = rail(aig.f1[i])
            rails[i] = (edit.gate(plan & 0xff, a, b), edit.gate(plan >> 8, na, nb))
    negative = []
    for i, (name, (_, lit)) in enumerate(zip(list(nl.outputs), aig.outputs)):
        positive, neg = rail(lit)
        nl.aliases[name] = positive
        port = f"sca_neg_{i}"
        edit.public(port, neg, must_be_zero=False)
        negative.append(port)
    # Prove that all rails settle to zero during precharge and exactly one
    # rail in each pair settles high during evaluation. Timing is separate.
    for evaluation in (False, True):
        observed = rails if evaluation else [net for pair in rails for net in pair]
        gold = Aig()
        for name in nl.inputs[:-1]:
            gold.new_input(name)
        for i in range(len(observed)):
            gold.add_output(str(i), TRUE if evaluation else FALSE)
        test = _cut(nl, lib, nl.inputs[:-1], {phase: evaluation}, {}, {}, observed)
        result = combinational_equiv(gold, test, conflict_limit)
        if result.status != "EQUIVALENT":
            raise ValueError(f"WDDL rail protocol proof returned {result.status}")
    return {"rail_pairs": len(rails), "evaluate": phase, "output_negative_rails": negative,
            "settled_rail_protocol": "EQUIVALENT"}


def _cut(nl, lib, symbolic, fixed, equal, parity, observed, *, flips=None):
    g = Aig()
    values = {CONST0: FALSE, CONST1: TRUE, **{n: g.new_input(n) for n in symbolic}}
    values.update({n: TRUE if bit else FALSE for n, bit in fixed.items()})
    for n, source in equal.items():
        values[n] = g.XOR(values[source[0]], values[source[1]]) if isinstance(source, tuple) else values[source]
    for n, names in parity.items():
        values[n] = reduce(g.XOR, (values[src] for src in names), FALSE)
    tables = {}
    for c in _ordered(nl, lib):
        model = lib.cells[c.type]
        pins = model.input_pins
        if len(pins) > 6 or len(model.output_pins) != 1:
            raise ValueError(f"unsupported Batch C combinational proof cell {c.type}")
        if c.type not in tables:
            tables[c.type] = model.truth_table()
        net = c.pins[model.output_pins[0]]
        lit = _build_tt(g, tables[c.type], len(pins), [values[nl.resolve(c.pins[p])] for p in pins])
        values[net] = g.XOR(lit, values[flips[net]]) if flips and net in flips else lit
    for i, n in enumerate(observed):
        word = n if isinstance(n, tuple) else (n,)
        g.add_output(str(i), reduce(g.XOR, (values[nl.resolve(bit)] for bit in word), FALSE))
    return g


def _proof(original, edit, keys, scan, conflict_limit, active_outputs, sca):
    lib, hardened = edit.lib, edit.nl
    symbolic = list(original.inputs)
    reads = list(original.outputs)
    actual = list(reads)
    cells = {c.name: c for c in hardened.cells}
    next_state_indexes = []
    fixed = {scan["scan_enable"]: False} if scan else {}
    if scan:
        fixed.update({chain["scan_in"]: False for chain in scan["chains"]})
    for c in original.cells:
        model = lib.cells[c.type]
        if _boundary(model):
            symbolic.extend(c.pins[p] for p in model.output_pins)
            if model.is_ff and "D" in model.input_pins:
                next_state_indexes.append(str(len(reads) + model.input_pins.index("D")))
            reads.extend(c.pins[p] for p in model.input_pins)
            actual.extend(cells[c.name].pins[p] for p in model.input_pins)
    symbolic = list(dict.fromkeys(n for n in symbolic if n not in fixed))
    # Equal next-state and control inputs maintain the replica/shadow relation.
    functional_observations = len(actual)
    invariants = [*edit.zero, *((a, b) for a, b in edit.checks if a != b),
                  *((d, *ds) for d, ds in edit.parity_next)]
    reads += [CONST0] * len(invariants)
    actual += invariants
    gold = _cut(original, lib, symbolic, fixed, {}, {}, reads)
    gate_fixed = {**fixed, **keys}
    if sca:
        gate_fixed[sca["evaluate"]] = True
    gate = _cut(hardened, lib, symbolic, gate_fixed, edit.equal, edit.parity, actual)
    result = combinational_equiv(gold, gate, conflict_limit)
    if result.status != "EQUIVALENT":
        raise ValueError(f"Batch C functional-mode LEC returned {result.status}: {result.reason}")
    report = {"lec_method": result.method, "lec": result.status}
    if edit.tmr_lanes:
        # Parallel Boolean fault simulation of the actual mapped voters and
        # their downstream circuit. Exactly one stored bit is upset per case.
        count = 4096
        rng = random.Random(719)
        injected = {n: 0 for n in edit.tmr_lanes}
        for i in range(count):
            injected[edit.tmr_lanes[rng.randrange(len(edit.tmr_lanes))]] |= 1 << i
        injected = {lane: mask for lane, mask in injected.items() if mask}
        salt = len(symbolic)
        fault_symbols = {lane: f"$evo$upset${salt + i}" for i, lane in enumerate(injected)}
        relation = {**edit.equal, **{lane: (edit.equal[lane], sym) for lane, sym in fault_symbols.items()}}
        test = _cut(hardened, lib, symbolic + list(fault_symbols.values()), gate_fixed, relation, edit.parity,
                    [*actual[:len(original.outputs)], "tmr_scrub_err"])
        ins = gold.random_patterns(count, 719)
        expected, _, _ = gold.simulate(ins, nbits=count)
        observed, _, _ = test.simulate({**ins, **{fault_symbols[n]: v for n, v in injected.items()}}, nbits=count)
        difference = reduce(int.__or__, (expected[str(i)] ^ observed[str(i)] for i, o in enumerate(original.outputs)
                                         if o in active_outputs), 0)
        alarms = observed[str(len(original.outputs))]
        report["tmr_fault_cases"] = count
        report["tmr_fault_lanes_sampled"] = len(injected)
        report["tmr_output_survival_pct"] = 100 * (count - difference.bit_count()) / count
        report["tmr_fault_detected_pct"] = 100 * alarms.bit_count() / count
    if keys:
        sample_count = 4096
        rng = random.Random(271)
        inputs = gold.random_patterns(sample_count, 271)
        indexes = [str(original.outputs.index(o)) for o in active_outputs]
        secret = sum(int(v) << i for i, v in enumerate(keys.values()))
        masks = dict.fromkeys(keys, 0)
        for i in range(sample_count):
            key = rng.randrange((1 << len(keys)) - 1)
            key += key >= secret
            for j, n in enumerate(keys):
                masks[n] |= ((key >> j) & 1) << i
        test = _cut(hardened, lib, symbolic + list(keys), fixed, edit.equal, edit.parity,
                    actual[:functional_observations])
        expected, _, _ = gold.simulate(inputs, nbits=sample_count)
        observed, _, _ = test.simulate({**inputs, **masks}, nbits=sample_count)
        diff = [expected[i] ^ observed[i] for i in indexes]
        report["wrong_key_samples"] = sample_count
        report["wrong_key_output_bit_pct"] = 100 * sum(v.bit_count() for v in diff) / (sample_count * len(indexes))
        report["wrong_key_output_vector_pct"] = 100 * reduce(int.__or__, diff, 0).bit_count() / sample_count
        reached = _key_fanout(hardened, lib, keys)
        output_reach = sum(hardened.resolve(o) in reached for o in active_outputs)
        report.update(edit.lock_sites)
        report["lock_reachable_output_bits"] = output_reach
        report["lock_output_bits"] = len(indexes)
        report["wrong_key_output_bit_structural_upper_pct"] = 100 * output_reach / len(indexes)
        if next_state_indexes:
            flips = sum((expected[i] ^ observed[i]).bit_count() for i in next_state_indexes)
            report["wrong_key_d_pin_bit_pct"] = 100 * flips / (sample_count * len(next_state_indexes))
    return report


def timing_views(nl, lib, options, scan):
    """Build scalar, functional-mode STA and switching views of the physical block."""
    from evohdl.eda.liberty import LibCell
    if options.set_guard_cell:
        from evohdl.eda.defense_set import settled_library
        lib = settled_library(lib, options.set_guard_cell)
    model_lib = replace(lib, cells=lib.cells.copy())
    fixed = {f"key_in[{i}]": CONST1 if options.secret >> i & 1 else CONST0 for i in range(options.key_bits)}
    outputs = nl.outputs
    if scan:
        fixed[scan["scan_enable"]] = CONST0
        fixed.update({c["scan_in"]: CONST0 for c in scan["chains"]})
        outputs = [n for n in outputs if n not in {c["scan_out"] for c in scan["chains"]}]
    cells, domains = [], {}
    for c in nl.cells:
        cell = lib.cells[c.type]
        resolved = {p: fixed.get(nl.resolve(n), n) for p, n in c.pins.items()}
        if cell.clock_gate or cell.scan_clock_gate:
            if cell.scan_clock_gate:
                clk, en, out, _ = cell.scan_clock_gate
                model_lib.cells[c.type] = replace(cell, clock_gate=(clk, en, out))
                domains[c.pins[out]] = replace(c, pins=resolved)
            else:
                domains[c.pins[cell.clock_gate[2]]] = replace(c, pins=resolved)
            continue
        if cell.is_ff and (bank := _bank_layout(cell)):
            clk, bits = bank
            for i, (d, q) in enumerate(bits):
                lane = f"{cell.name}::defense_lane{i}"
                normalized = {new: replace(cell.pins[old], name=new, arcs=[replace(a, related_pin="CLK")
                              for a in cell.pins[old].arcs if a.related_pin == clk])
                              for old, new in ((d, "D"), (q, "Q"), (clk, "CLK"))}
                model_lib.cells[lane] = LibCell(lane, 0, pins=normalized, is_ff=True)
                cells.append(NCell(f"{c.name}_lane{i}", lane, {"CLK": resolved[clk], "D": resolved[d], "Q": resolved[q]}))
            continue
        if cell.is_ff and c.type in nl.macro_verilog:
            # A scan wrapper around a plain flip-flop has already reduced D
            # under SE=0. Its source type supplies the timing arcs.
            kind = c.type.removeprefix("EVOHDL_SCAN_")
            if kind in lib.cells:
                cell = lib.cells[kind]
        cells.append(replace(c, type=cell.name, pins={p: n for p, n in resolved.items() if p in cell.pins}))
    timing = replace(nl, cells=cells, inputs=[n for n in nl.inputs if n not in fixed], outputs=outputs)
    functional = cycle_view(timing, model_lib, domains)
    return timing, functional, model_lib


def apply(nl, lib, options, *, scan=None, conflict_limit=200_000):
    """Apply to a bounded mapped block. Prove the primary outputs and state cuts."""
    if options.set_guard_cell:
        from evohdl.eda.defense_set import settled_library
        lib = settled_library(lib, options.set_guard_cell)
    edit = _Edit(nl, lib)
    outputs = [n for n in nl.outputs if not scan or n not in {c["scan_out"] for c in scan["chains"]}]
    report = {}
    if options.sca:
        if options.tmr or options.safe_fsm or options.key_bits or options.lockstep or scan:
            raise ValueError("synthesize the WDDL block separately from sequential protection or logic locking")
        report["sca"] = _wddl(edit, options.sca_modules, conflict_limit)
    if options.safe_fsm:
        report["fsm_state_bits"] = list(_safe_fsm(edit, options.state))
    if options.tmr:
        report["tmr_registers"] = len(_tmr(edit, options.registers))
    keys = _lock(edit, options.key_bits, options.secret, outputs, scan) if options.key_bits else {}
    if options.lockstep:
        report["lockstep_registers"] = _lockstep(edit, outputs)
    if options.set_guard_cell:
        from evohdl.eda.defense_set import insert
        report["set_filter"] = insert(edit, options, outputs)
    if keys:
        report["key_bits"] = len(keys)
    report.update(_proof(nl, edit, keys, scan, conflict_limit, outputs, report.get("sca")))
    return edit.nl, report
