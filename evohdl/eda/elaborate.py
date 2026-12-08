"""
elaborate.py -- Verilog-subset AST -> AIG (bit-blasting) with hierarchy flattening, parameters, symbolic execution of
always blocks (if / case / blocking+nonblocking) and latch (register) extraction.

Semantics mirror hdl/pysim.py exactly (unsigned, context-determined widths), and the test-suite checks that by
fuzzing random expressions and by simulating every sequential seed cycle-by-cycle against pysim.

Cycle model: every always block with an edge in its sensitivity list is one synchronous process on a single implicit
clock; the asynchronous-reset branch is modelled as a synchronous one (reset sampled at the edge), which matches the
cycle-level behaviour of the testbenches (reset is held through the clock edge). Register initial value = 0.
Unsupported (raises UnsupportedSyntax): signed arithmetic, division by non-powers of two, variable part-selects,
combinational loops, multiple clock domains semantics (they are all treated as one clock), tri-state.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from evohdl.eda.aig import Aig, FALSE, TRUE
from evohdl.hdl.ast_nodes import (
    Always, Assign, Binary, Block, Call, Case, Concat, ContAssign, Ident, If, Instance, Module, NetDecl, Nop, Num,
    ParamDecl, PortDecl, Repl, Select, SourceFile, Ternary, Unary,
)
from evohdl.hdl.lexer import UnsupportedSyntax
from evohdl.hdl.parser import parse_source
from evohdl.hdl.pysim import Widths, self_width

Bits = List[int]


# ------------------------------------------------------------------ bit-vector helpers
def ext(bits: Bits, w: int) -> Bits:
    return list(bits[:w]) + [FALSE] * max(0, w - len(bits))


def const_bits(v: int, w: int) -> Bits:
    return [TRUE if (v >> i) & 1 else FALSE for i in range(w)]


CMP_STYLE = "xnor"        # "xnor" | "chain": shared multi-relation comparator formulation (multi-start knob)
USED_KNOBS: set = set()   # which knobs the last elaboration actually exercised (so flow only multi-starts what matters)
SHARE_RESOURCES = False  # automatic resource sharing (shifters across exclusive case branches); a knob so the flow can also try it off
CS_STYLE = "p"            # "p" | "maj": full-adder carry form inside compress_columns (counter trees, multi-operand adds)
FA_STYLE = "maj"          # "maj" | "p": carry formulation of add_bits (a multi-start knob, see flow.run_flow)


def _add_prefix(g: Aig, a: Bits, b: Bits, cin: int, kind: str = "sk") -> Tuple[Bits, int]:
    """Parallel-prefix adders over positions 0..n (0 = carry-in). kind: sk = Sklansky (min depth, high fanout), ks = Kogge-Stone
    (min depth, most area), bk = Brent-Kung (2log n-1 depth, least area), hc = Han-Carlson (log n + 1 depth, ~half of KS area)."""
    n = len(a)
    pp = [g.XOR(x, y) for x, y in zip(a, b)]
    G = [cin] + [g.AND(x, y) for x, y in zip(a, b)]          # position 0 = carry-in, position k+1 = bit k
    P = [FALSE] + [g.OR(x, y) for x, y in zip(a, b)]
    N = n + 1

    def comb(i: int, j: int, G=G, P=P):
        G[i] = g.OR(G[i], g.AND(P[i], G[j]))
        P[i] = g.AND(P[i], P[j])

    def comb_many(pairs):                                      # all pairs read the pre-level values (Kogge-Stone style levels)
        old = [(G[j], P[j]) for _, j in pairs]
        for (i, _), (gj, pj) in zip(pairs, old):
            G[i] = g.OR(G[i], g.AND(P[i], gj))
            P[i] = g.AND(P[i], pj)

    if kind == "ks":
        step = 1
        while step < N:
            comb_many([(i, i - step) for i in range(step, N)])
            step <<= 1
    elif kind == "bk":
        d = 1
        while d < N:                                           # up-sweep
            for i in range(2 * d - 1, N, 2 * d):
                comb(i, i - d)
            d <<= 1
        d >>= 1
        while d >= 1:                                          # down-sweep
            for i in range(3 * d - 1, N, 2 * d):
                comb(i, i - d)
            d >>= 1
    elif kind == "hc":
        comb_many([(i, i - 1) for i in range(1, N, 2)])        # odd positions absorb their neighbour
        step = 2
        while step < N:
            comb_many([(i, i - step) for i in range(1, N, 2) if i - step >= 1])   # Kogge-Stone on the odd positions
            step <<= 1
        comb_many([(i, i - 1) for i in range(2, N, 2)])        # even positions finish with one more level
    else:                                                      # Sklansky
        d = 0
        while (1 << d) <= n:
            for i in range(N):
                if (i >> d) & 1:
                    comb(i, ((i >> d) << d) - 1)
            d += 1
    return [g.XOR(pp[i], G[i]) for i in range(n)], G[n]


def add_bits(g: Aig, a: Bits, b: Bits, cin: int = FALSE) -> Tuple[Bits, int]:
    out, c = [], cin
    USED_KNOBS.add("fa")
    if FA_STYLE in ("prefix", "ks", "bk", "hc") and len(a) > 3:
        return _add_prefix(g, a, b, cin, "sk" if FA_STYLE == "prefix" else FA_STYLE)
    for x, y in zip(a, b):
        p = g.XOR(x, y)
        out.append(g.XOR(p, c))
        if FA_STYLE == "p":                                # propagate form: AND(p, c) is shared with the sum XOR (7 ANDs/bit)
            c = g.OR(g.AND(x, y), g.AND(p, c))
        else:                                              # majority form: 4 ANDs/bit when only the carry is used
            c = g.OR(g.AND(x, y), g.AND(c, g.OR(x, y)))
    return out, c


def compress_columns(g: Aig, cols: List[Bits], w: int) -> Bits:
    """Column compression (counter tree): reduce every bit column to one bit with full/half adders, carries moving to the
    next column; the minimal-adder structure for multi-operand sums and partial-product arrays."""
    out: Bits = []
    USED_KNOBS.add("cs")
    for i in range(w):
        col = cols[i]
        while len(col) >= 3:
            a, b, c = col.pop(0), col.pop(0), col.pop(0)
            pab = g.XOR(a, b)
            s = g.XOR(pab, c)
            if CS_STYLE == "p":                            # AND(pab, c) is already inside XOR(pab, c): FA = 7 ANDs, not 8
                cy = g.OR(g.AND(a, b), g.AND(pab, c))
            else:
                cy = g.OR(g.AND(a, b), g.AND(c, g.OR(a, b)))
            col.append(s)
            if i + 1 < w:
                cols[i + 1].append(cy)
        if len(col) == 2:
            a, b = col
            col = [g.XOR(a, b)]
            if i + 1 < w:
                cols[i + 1].append(g.AND(a, b))
        out.append(col[0] if col else FALSE)
    return out


def multi_add(g: Aig, operands: List[Bits], w: int) -> Bits:
    cols: List[Bits] = [[] for _ in range(w)]
    for op in operands:
        for i, bit in enumerate(op[:w]):
            if bit != FALSE:
                cols[i].append(bit)
    return compress_columns(g, cols, w)


def sub_bits(g: Aig, a: Bits, b: Bits) -> Tuple[Bits, int]:
    return add_bits(g, a, [l ^ 1 for l in b], TRUE)


def mul_bits(g: Aig, a: Bits, b: Bits, w: int) -> Bits:
    # shift-and-add array: measured smaller than a column-compression tree on mul8 (1857 vs 1939 um^2, sky130)
    acc = [FALSE] * w
    for i in range(min(w, len(b))):
        if b[i] == FALSE:
            continue
        part = [FALSE] * i + [g.AND(b[i], a[j]) for j in range(len(a))]
        acc, _ = add_bits(g, acc, ext(part, w))
    return acc


def _comparison_pairs_used_twice(module) -> set:
    """Unordered operand pairs (by AST text) that appear in >= 2 comparison operators of the module."""
    import dataclasses
    counts: Dict[frozenset, int] = {}

    def walk(node):
        if isinstance(node, (list, tuple)):
            for x in node:
                walk(x)
        elif dataclasses.is_dataclass(node) and not isinstance(node, type):
            if isinstance(node, Binary) and node.op in ("==", "!=", "===", "!==", "<", "<=", ">", ">="):
                k = frozenset((repr(node.left), repr(node.right)))
                counts[k] = counts.get(k, 0) + 1
            for f in dataclasses.fields(node):
                walk(getattr(node, f.name))
    walk(module)
    return {k for k, c in counts.items() if c >= 2 and len(k) == 2}


def shared_compare(g: Aig, a: Bits, b: Bits) -> Tuple[int, int, int]:
    """(eq, a<b, a>b) from ONE xnor row: lt via xnor-chain, gt = ~lt & ~eq (what ABC converges to; ~94 vs 123 ANDs for 16 bits)."""
    USED_KNOBS.add("cmp")
    if CMP_STYLE == "tree":                   # balanced (lt, gt) combine tree: log depth (speed variant)
        nodes = [(g.AND(p ^ 1, q), g.AND(p, q ^ 1)) for p, q in zip(a, b)]          # LSB first
        while len(nodes) > 1:
            nxt = []
            for i in range(0, len(nodes) - 1, 2):
                (llo, glo), (lhi, ghi) = nodes[i], nodes[i + 1]
                nxt.append((g.OR(lhi, g.AND(ghi ^ 1, llo)), g.OR(ghi, g.AND(lhi ^ 1, glo))))
            if len(nodes) % 2:
                nxt.append(nodes[-1])
            nodes = nxt
        lt, gt = nodes[0]
        return g.AND(lt ^ 1, gt ^ 1), lt, gt
    if CMP_STYLE == "chain":                  # two ripple chains sharing the per-bit a&~b / ~a&b terms; eq = ~lt & ~gt
        lt = gt = FALSE
        for p, q in zip(a, b):
            gl, gg = g.AND(p ^ 1, q), g.AND(p, q ^ 1)
            lt = g.OR(gl, g.AND(gg ^ 1, lt))
            gt = g.OR(gg, g.AND(gl ^ 1, gt))
        return g.AND(lt ^ 1, gt ^ 1), lt, gt
    x = [g.XNOR(p, q) for p, q in zip(a, b)]
    eq = g.AND_many(x)
    lt = FALSE
    for i in range(len(a)):
        lt = g.OR(g.AND(a[i] ^ 1, b[i]), g.AND(x[i], lt))
    gt = g.AND(lt ^ 1, eq ^ 1)
    return eq, lt, gt


def eq_bits(g: Aig, a: Bits, b: Bits) -> int:
    return g.AND_many([g.XNOR(x, y) for x, y in zip(a, b)])


def lt_bits(g: Aig, a: Bits, b: Bits) -> int:
    return sub_bits(g, a, b)[1] ^ 1          # a < b  <=>  no carry out of a + ~b + 1


def shift_const(bits: Bits, n: int, left: bool) -> Bits:
    w = len(bits)
    if left:
        return ([FALSE] * min(n, w) + bits)[:w]
    return (bits[n:] + [FALSE] * min(n, w))[:w]


def shift_var(g: Aig, bits: Bits, amt: Bits, left: bool) -> Bits:
    w = len(bits)
    cur = list(bits)
    big = FALSE
    for k, s in enumerate(amt):
        if (1 << k) >= w:
            big = g.OR(big, s)
            continue
        sh = shift_const(cur, 1 << k, left)
        cur = [g.MUX(s, sh[i], cur[i]) for i in range(w)]
    return [g.AND(l, big ^ 1) for l in cur]


def reduce_or(g: Aig, bits: Bits) -> int:
    return g.OR_many(bits)


def mux_bits(g: Aig, s: int, a: Bits, b: Bits) -> Bits:
    return [g.MUX(s, x, y) for x, y in zip(a, b)]


# ------------------------------------------------------------------ module instance
def _walk_assigned(stmt, out: set):
    def lhs_names(l):
        if isinstance(l, Ident):
            out.add(l.name)
        elif isinstance(l, Select):
            lhs_names(l.base)
        elif isinstance(l, Concat):
            for p in l.parts:
                lhs_names(p)

    if isinstance(stmt, Assign):
        lhs_names(stmt.lhs)
    elif isinstance(stmt, Block):
        for s in stmt.stmts:
            _walk_assigned(s, out)
    elif isinstance(stmt, If):
        _walk_assigned(stmt.then, out)
        if stmt.other is not None:
            _walk_assigned(stmt.other, out)
    elif isinstance(stmt, Case):
        for it in stmt.items:
            _walk_assigned(it.body, out)


def _is_signed(e) -> bool:
    return isinstance(e, Call) and e.name == "$signed" and len(e.args) == 1


def _signed_shift_roots(node, out: set) -> set:
    """ids of `$signed(x) >>> n` expressions that are the WHOLE right-hand side of an assignment. Elsewhere Verilog's
    signedness depends on the surrounding expression, which this elaborator does not model, so it stays unsupported."""
    import dataclasses
    if isinstance(node, (list, tuple)):
        for x in node:                                  # NetDecl initialisers are (name, expr) tuples
            if isinstance(node, tuple) and isinstance(x, Binary) and x.op == ">>>" and _is_signed(x.left):
                out.add(id(x))
            _signed_shift_roots(x, out)
    elif dataclasses.is_dataclass(node):
        for f in dataclasses.fields(node):
            v = getattr(node, f.name)
            if isinstance(v, Binary) and v.op == ">>>" and _is_signed(v.left) and f.name not in ("left", "right", "then", "other", "cond", "operand"):
                out.add(id(v))
            _signed_shift_roots(v, out)
    return out


class ModInst:
    def __init__(self, el: "Elaborator", module: Module, prefix: str, overrides: Dict[str, int], top: bool):
        self.el, self.g, self.module, self.prefix = el, el.g, module, prefix
        self.W = Widths(module, overrides)
        self.share_pairs = _comparison_pairs_used_twice(module)       # operand pairs compared more than once
        self.cmp_cache: Dict[Tuple[tuple, tuple], Tuple[int, int, int]] = {}
        self.env: Dict[str, Bits] = {n: [FALSE] * w for n, w in self.W.sig.items()}
        self.inputs: List[str] = []
        self.outputs: List[str] = []
        self.port_order: List[str] = []
        ports: List[PortDecl] = [p for p in module.ports if isinstance(p, PortDecl)]
        ports += [it for it in module.items if isinstance(it, PortDecl)]
        for pd in ports:
            for n in pd.names:
                (self.inputs if pd.direction == "input" else self.outputs).append(n)
        names = [p for p in module.ports if isinstance(p, str)]
        self.port_order = names or [n for pd in module.ports if isinstance(pd, PortDecl) for n in pd.names]
        self.assigns: List[ContAssign] = []
        self.comb: List[Always] = []
        self.clocked: List[Always] = []
        self.children: List[Tuple[Instance, "ModInst"]] = []
        self.reg_names: Dict[int, set] = {}
        for it in module.items:
            if isinstance(it, ContAssign):
                self.assigns.append(it)
            elif isinstance(it, NetDecl):
                for n, init in it.items:
                    if init is not None:
                        self.assigns.append(ContAssign(Ident(n), init))
            elif isinstance(it, Always):
                edged = it.sens is not None and any(e for e, _ in it.sens)
                (self.clocked if edged else self.comb).append(it)
            elif isinstance(it, Instance):
                child_mod = el.modules.get(it.module)
                if child_mod is None:
                    raise UnsupportedSyntax(f"instance of undefined module '{it.module}' (black boxes are not supported)")
                ov = self._child_overrides(it, child_mod)
                self.children.append((it, ModInst(el, child_mod, f"{prefix}{it.name}.", ov, False)))
        # top-level inputs become AIG inputs
        if top:
            for n in self.inputs:
                w = self.W.sig[n]
                self.env[n] = [self.g.new_input(self._bitname(n, i, w)) for i in range(w)]
        # registers -> latches
        self.regs: Dict[str, Bits] = {}
        for k, blk in enumerate(self.clocked):
            assigned: set = set()
            _walk_assigned(blk.body, assigned)
            self.reg_names[k] = assigned
            for n in sorted(assigned):                       # sorted: set order of strings depends on PYTHONHASHSEED
                if n in self.regs:
                    raise UnsupportedSyntax(f"register '{n}' is assigned in more than one clocked block")
                w = self.W.sig[n]
                q = [self.g.new_latch(self._bitname(n, i, w), 0) for i in range(w)]
                self.regs[n] = q
                self.env[n] = list(q)

    def _bitname(self, n: str, i: int, w: int) -> str:
        return f"{self.prefix}{n}" if w == 1 else f"{self.prefix}{n}[{i}]"

    def _child_overrides(self, inst: Instance, child: Module) -> Dict[str, int]:
        decl_order = [n for pd in child.header_params for n, _ in pd.items]
        decl_order += [n for it in child.items if isinstance(it, ParamDecl) and not it.local for n, _ in it.items]
        ov: Dict[str, int] = {}
        for pos, (name, e) in enumerate(inst.params):
            key = name if name is not None else (decl_order[pos] if pos < len(decl_order) else None)
            if key is None:
                raise UnsupportedSyntax("too many positional parameter overrides")
            ov[key] = self.W.const(e)
        return ov

    # -------------------------------------------------------------- expressions
    def ev(self, e, ctx: int) -> Bits:
        g = self.g
        if isinstance(e, Num):
            return const_bits(e.value or 0, ctx) if e.value is not None else [FALSE] * ctx
        if isinstance(e, Ident):
            ent = getattr(self, "_share", {}).get(id(e)) if SHARE_RESOURCES else None
            if ent is not None and ent[0] == "ident":                     # a shift wire used inside a shared-shifter case branch
                _, bn, grp, wname = ent
                wd = self.W.sig.get(wname, ctx)
                r = self._shared_shift(grp, self.ev(bn.left, wd), bn, bn.op in ("<<", "<<<"), self.ev(bn.right, self_width(bn.right, self.W)))
                if r is not None:
                    return ext(r, ctx)
            if e.name in self.env:
                return ext(self.env[e.name], ctx)
            if e.name in self.W.params:
                return const_bits(self.W.params[e.name], ctx)
            raise UnsupportedSyntax(f"unknown identifier '{e.name}'")
        if isinstance(e, Select):
            base = self.ev(e.base, max(self_width(e.base, self.W), 1))
            if e.mode == "bit":
                try:
                    i = self.W.const(e.hi)
                    return ext([base[i] if 0 <= i < len(base) else FALSE], ctx)
                except UnsupportedSyntax:
                    idx = self.ev(e.hi, self_width(e.hi, self.W))
                    # variable bit-select -> binary mux tree over the index bits (LSB first); out-of-range index reads 0.
                    # (31 muxes for 32:1, and the mux structure is visible to the technology mapper.)
                    level = [base[i] if i < len(base) else FALSE for i in range(1 << len(idx))]
                    for s_bit in idx:
                        level = [g.MUX(s_bit, level[2 * j + 1], level[2 * j]) for j in range(len(level) // 2)]
                    return ext([level[0]], ctx)
            if e.mode == "part":
                hi, lo = self.W.const(e.hi), self.W.const(e.lo)
                a, b = min(hi, lo), max(hi, lo)
                return ext(base[a:b + 1], ctx)
            start = self.W.const(e.hi)   # variable base of +:/-: unsupported
            width = self.W.const(e.lo)
            lo = start if e.mode == "+:" else start - width + 1
            return ext(base[max(lo, 0):max(lo, 0) + width], ctx)
        if isinstance(e, Unary):
            op = e.op
            if op in {"&", "|", "^", "~&", "~|", "~^"}:
                ob = self.ev(e.operand, self_width(e.operand, self.W))
                r = g.AND_many(ob) if op in ("&", "~&") else g.OR_many(ob) if op in ("|", "~|") else None
                if r is None:
                    layer = list(ob) or [FALSE]                 # balanced XOR tree: same node count as a chain, log depth
                    while len(layer) > 1:
                        layer = [g.XOR(layer[i], layer[i + 1]) if i + 1 < len(layer) else layer[i] for i in range(0, len(layer), 2)]
                    r = layer[0]
                if op.startswith("~"):
                    r ^= 1
                return ext([r], ctx)
            if op == "!":
                return ext([reduce_or(g, self.ev(e.operand, self_width(e.operand, self.W))) ^ 1], ctx)
            v = self.ev(e.operand, ctx)
            if op == "~":
                return [l ^ 1 for l in v]
            if op == "-":
                return sub_bits(g, [FALSE] * ctx, v)[0]
            return v
        if isinstance(e, Binary):
            return self._binary(e, ctx)
        if isinstance(e, Ternary):
            c = reduce_or(g, self.ev(e.cond, self_width(e.cond, self.W)))
            return mux_bits(g, c, self.ev(e.then, ctx), self.ev(e.other, ctx))
        if isinstance(e, Concat):
            out: Bits = []
            for p in reversed(e.parts):
                out += self.ev(p, self_width(p, self.W))
            return ext(out, ctx)
        if isinstance(e, Repl):
            unit: Bits = []
            for p in reversed(e.parts):
                unit += self.ev(p, self_width(p, self.W))
            return ext(unit * self.W.const(e.count), ctx)
        if isinstance(e, Call):
            raise UnsupportedSyntax(f"system function {e.name} is not supported by the elaborator")
        raise UnsupportedSyntax(f"cannot elaborate {type(e).__name__}")

    def _sext(self, e, w: int) -> Bits:
        own = self_width(e, self.W)
        bits = self.ev(e, own)
        return bits[:w] if w <= own else bits + [bits[-1]] * (w - own)

    def _binary(self, e: Binary, ctx: int) -> Bits:
        g, op = self.g, e.op
        if op in ("&&", "||"):
            a = reduce_or(g, self.ev(e.left, self_width(e.left, self.W)))
            b = reduce_or(g, self.ev(e.right, self_width(e.right, self.W)))
            return ext([g.AND(a, b) if op == "&&" else g.OR(a, b)], ctx)
        if op in ("==", "!=", "===", "!==", "<", "<=", ">", ">="):
            cw = max(self_width(e.left, self.W), self_width(e.right, self.W))
            if _is_signed(e.left) and _is_signed(e.right):             # signed compare = unsigned compare with both MSBs flipped
                a, b = (self._sext(x.args[0], cw) for x in (e.left, e.right))
                a, b = a[:-1] + [a[-1] ^ 1], b[:-1] + [b[-1] ^ 1]
                pair = None
            else:                                                       # mixed signedness is unsigned in Verilog
                a, b = (self.ev(x.args[0] if _is_signed(x) else x, cw) for x in (e.left, e.right))
                pair = frozenset((repr(e.left), repr(e.right)))
            if pair in self.share_pairs and cw >= 8:                   # several comparisons of the same wide operands: share logic
                swapped = repr(e.left) > repr(e.right)
                A, B = (b, a) if swapped else (a, b)
                key = (tuple(A), tuple(B))
                if key not in self.cmp_cache:
                    self.cmp_cache[key] = shared_compare(g, A, B)
                eq, lt, gt = self.cmp_cache[key]                      # relations of (A, B)
                lt_e, gt_e = (gt, lt) if swapped else (lt, gt)        # relations of (left, right)
                if op in ("==", "==="):
                    r = eq
                elif op in ("!=", "!=="):
                    r = eq ^ 1
                elif op == "<":
                    r = lt_e
                elif op == ">":
                    r = gt_e
                elif op == "<=":
                    r = gt_e ^ 1
                else:
                    r = lt_e ^ 1
                return ext([r], ctx)
            if op in ("==", "==="):
                r = eq_bits(g, a, b)
            elif op in ("!=", "!=="):
                r = eq_bits(g, a, b) ^ 1
            elif op == "<":
                r = lt_bits(g, a, b)
            elif op == ">":
                r = lt_bits(g, b, a)
            elif op == "<=":
                r = lt_bits(g, b, a) ^ 1
            else:
                r = lt_bits(g, a, b) ^ 1
            return ext([r], ctx)
        if op == ">>>" and _is_signed(e.left):
            roots = self.__dict__.get("_sroots")
            if roots is None:
                roots = self._sroots = _signed_shift_roots(self.module, set())
            if id(e) not in roots:
                raise UnsupportedSyntax("signed shift inside a larger expression is not supported")
            a = self._sext(e.left.args[0], max(ctx, self_width(e.left.args[0], self.W)))
            try:
                n = self.W.const(e.right)
                return [a[min(i + n, len(a) - 1)] for i in range(ctx)]
            except UnsupportedSyntax:
                amt = self.ev(e.right, self_width(e.right, self.W))
                sign = a[-1]
                flipped = [g.XOR(x, sign) for x in a]             # asr(x) = s ^ lsr(x ^ s)
                return [g.XOR(x, sign) for x in shift_var(g, flipped, amt, False)][:ctx]
        if op in ("<<", ">>", "<<<", ">>>"):
            a = self.ev(e.left, ctx)
            left = op in ("<<", "<<<")
            try:
                return shift_const(a, self.W.const(e.right), left)
            except UnsupportedSyntax:
                ent = getattr(self, "_share", {}).get(id(e)) if SHARE_RESOURCES else None
                if ent is not None and ent[0] == "bin":
                    shared = self._shared_shift(ent[1], a, e, left, self.ev(e.right, self_width(e.right, self.W)))
                    if shared is not None:
                        return shared
                return shift_var(g, a, self.ev(e.right, self_width(e.right, self.W)), left)
        if op == "**":
            raise UnsupportedSyntax("power operator '**' is not supported")
        if op == "+":
            terms: List = []

            def flat(x):
                if isinstance(x, Binary) and x.op == "+":
                    flat(x.left)
                    flat(x.right)
                else:
                    terms.append(x)
            flat(e)
            if len(terms) >= 3:                       # a + b + c + ... -> one carry-save column compression
                return multi_add(g, [self.ev(t, ctx) for t in terms], ctx)
        a, b = self.ev(e.left, ctx), self.ev(e.right, ctx)
        if op == "+":
            return add_bits(g, a, b)[0]
        if op == "-":
            return sub_bits(g, a, b)[0]
        if op == "*":
            return mul_bits(g, a, b, ctx)
        if op == "&":
            return [g.AND(x, y) for x, y in zip(a, b)]
        if op == "|":
            return [g.OR(x, y) for x, y in zip(a, b)]
        if op == "^":
            return [g.XOR(x, y) for x, y in zip(a, b)]
        if op in ("~^", "^~"):
            return [g.XNOR(x, y) for x, y in zip(a, b)]
        if op in ("/", "%"):
            try:
                n = self.W.const(e.right)
            except UnsupportedSyntax:
                n = 0
            if n > 0 and n & (n - 1) == 0:
                k = n.bit_length() - 1
                return shift_const(a, k, False) if op == "/" else [x if i < k else FALSE for i, x in enumerate(a)]
            raise UnsupportedSyntax("division/modulo is supported only by constant powers of two")
        raise UnsupportedSyntax(f"binary operator {op!r}")

    # -------------------------------------------------------------- statements
    def _target_width(self, lhs) -> int:
        if isinstance(lhs, Concat):
            return sum(self._target_width(p) for p in lhs.parts)
        return self_width(lhs, self.W)

    def store(self, lhs, bits: Bits, env: Dict[str, Bits]):
        g = self.g
        if isinstance(lhs, Ident):
            env[lhs.name] = ext(bits, self.W.sig[lhs.name])
        elif isinstance(lhs, Select):
            name = lhs.base.name
            cur = list(env[name])
            if lhs.mode == "bit":
                try:
                    i = self.W.const(lhs.hi)
                    if 0 <= i < len(cur):
                        cur[i] = bits[0]
                except UnsupportedSyntax:
                    idx = self.ev(lhs.hi, self_width(lhs.hi, self.W))
                    for i in range(len(cur)):
                        cur[i] = g.MUX(eq_bits(g, idx, const_bits(i, len(idx))), bits[0], cur[i])
            elif lhs.mode == "part":
                hi, lo = self.W.const(lhs.hi), self.W.const(lhs.lo)
                a, b = min(hi, lo), max(hi, lo)
                for k in range(b - a + 1):
                    cur[a + k] = bits[k] if k < len(bits) else FALSE
            else:
                raise UnsupportedSyntax("indexed part-select as assignment target")
            env[name] = cur
        elif isinstance(lhs, Concat):
            shift = 0
            for p in reversed(lhs.parts):
                pw = self._target_width(p)
                self.store(p, ext(bits[shift:shift + pw], pw), env)
                shift += pw
        else:
            raise UnsupportedSyntax("unsupported assignment target")

    def _merge(self, cond: int, e1: Dict[str, Bits], e2: Dict[str, Bits]) -> Dict[str, Bits]:
        out = dict(e1)
        for k in sorted(set(e1) | set(e2)):          # sorted: string-set order depends on PYTHONHASHSEED (non-reproducible AIGs)
            a, b = e1.get(k), e2.get(k)
            if a is None or b is None or a == b:
                out[k] = a if a is not None else b
            else:
                out[k] = mux_bits(self.g, cond, a, b)
        return out

    def _merge_onehot(self, conds: List[int], envs: List[Dict[str, Bits]], dflt: Dict[str, Bits]) -> Dict[str, Bits]:
        """Parallel (one-hot AND-OR) selection for mutually exclusive conditions -- the structure Yosys builds for $pmux.
        value = OR_i(cond_i & val_i) | (no-match & default); about 2N-1 gates/bit instead of 3N for a mux chain."""
        g = self.g
        none = g.AND_many([c ^ 1 for c in conds])
        keys = set(dflt)
        for e in envs:
            keys |= set(e)
        keys = sorted(keys)
        out = dict(dflt)
        for k in keys:
            dv = dflt.get(k)
            vals = [e.get(k) for e in envs]
            first = next((v for v in vals + [dv] if v is not None), None)
            dvf = dv if dv is not None else first
            vals = [v if v is not None else dvf for v in vals]
            if all(v == dvf for v in vals):
                out[k] = dvf
                continue
            w = max(len(v) for v in vals + [dvf])
            vals = [ext(v, w) for v in vals]
            d = ext(dvf, w)
            out[k] = [g.OR_many([g.AND(c, v[b]) for c, v in zip(conds, vals)] + [g.AND(none, d[b])]) for b in range(w)]
        return out

    def exec_stmt(self, st, env: Dict[str, Bits], nb: Optional[Dict[str, Bits]]):
        g = self.g
        if isinstance(st, Nop):
            return env, nb
        if isinstance(st, Assign):
            lw = self._target_width(st.lhs)
            bits = self.ev(st.rhs, max(self_width(st.rhs, self.W), lw))
            env = dict(env)
            if nb is not None:
                nb = dict(nb)
            saved = self.env
            self.env = env           # rhs of the NEXT statement must see blocking updates
            if st.blocking or nb is None:
                self.store(st.lhs, bits, env)
                if nb is not None:   # blocking assignment inside a clocked block also defines the register's next value
                    self.store(st.lhs, bits, nb)
            else:
                self.store(st.lhs, bits, nb)
            self.env = saved
            return env, nb
        if isinstance(st, Block):
            for s in st.stmts:
                saved = self.env
                self.env = env
                env, nb = self.exec_stmt(s, env, nb)
                self.env = saved
            return env, nb
        if isinstance(st, If):
            saved = self.env
            self.env = env
            c = reduce_or(g, self.ev(st.cond, self_width(st.cond, self.W)))
            e1, n1 = self.exec_stmt(st.then, dict(env), dict(nb) if nb is not None else None)
            e2, n2 = (self.exec_stmt(st.other, dict(env), dict(nb) if nb is not None else None)
                      if st.other is not None else (env, nb))
            self.env = saved
            env = self._merge(c, e1, e2)
            nb = self._merge(c, n1, n2) if nb is not None else None
            return env, nb
        if isinstance(st, Case):
            saved = self.env
            self.env = env
            cw = max([self_width(st.expr, self.W)] + [self_width(l, self.W) for it in st.items if it.labels for l in it.labels])
            sel = self.ev(st.expr, cw)
            results = []
            default = None
            saved_share = getattr(self, "_share", {})
            self._share = dict(saved_share)
            _plan = self._plan_shift_sharing(st, sel, cw)
            if _plan:
                USED_KNOBS.add("share")                                   # lets elaborate_variants offer the shared build as a start
                if SHARE_RESOURCES:
                    self._share.update(_plan)
            for it in st.items:
                e1, n1 = self.exec_stmt(it.body, dict(env), dict(nb) if nb is not None else None)
                if it.labels is None:
                    default = (e1, n1)
                    continue
                conds = [self._label_cond(st.kind, sel, l, cw) for l in it.labels]
                results.append((self.g.OR_many(conds), e1, n1))
            self._share = saved_share
            self.env = saved
            cur_e, cur_n = default if default is not None else (env, nb)
            if st.kind == "case" and len(results) >= 3:
                consts = []
                for it in st.items:
                    for l in (it.labels or []):
                        lb = self.ev(l, cw)
                        consts.append(sum((1 << i) for i, x in enumerate(lb) if x == TRUE) if all(x in (TRUE, FALSE) for x in lb) else None)
                if None not in consts and len(set(consts)) == len(consts):      # constant, pairwise distinct labels: exclusive
                    conds = [c for c, _, _ in results]
                    ne = self._merge_onehot(conds, [e for _, e, _ in results], cur_e)
                    nn = self._merge_onehot(conds, [n for _, _, n in results], cur_n) if nb is not None else None
                    return ne, nn
            for cond, e1, n1 in reversed(results):
                cur_e = self._merge(cond, e1, cur_e)
                cur_n = self._merge(cond, n1, cur_n) if nb is not None else None
            return cur_e, cur_n
        raise UnsupportedSyntax(f"cannot elaborate statement {type(st).__name__}")

    # ---- resource sharing: one barrel shifter for the SLL/SRL (>>>) branches of a case with exclusive constant labels
    def _plan_shift_sharing(self, st, sel, cw):
        """Groups the direct `lhs = x << s` / `lhs = x >> s` branch bodies of an exclusive `case` that use the same x and s. Sharing
        is only valid when at most one branch can be taken (constant, pairwise distinct labels): then the direction signal is
        just the OR of the left-branch conditions, and ONE right shifter (+ bit reversal) serves both directions."""
        if st.kind != "case":
            return {}
        consts, conds, nodes = [], [], []
        shift_wires = {a.lhs.name: a.rhs for a in self.assigns
                       if isinstance(a.lhs, Ident) and isinstance(a.rhs, Binary) and a.rhs.op in ("<<", ">>", "<<<", ">>>")}
        regs = []
        for it in st.items:
            if it.labels is None:
                conds.append(None)
            else:
                for l in it.labels:
                    lb = self.ev(l, cw)
                    if not all(x in (TRUE, FALSE) for x in lb):
                        return {}
                    consts.append(sum((1 << i) for i, x in enumerate(lb) if x == TRUE))
                conds.append(self.g.OR_many([self._label_cond(st.kind, sel, l, cw) for l in it.labels]))
            body = it.body
            while isinstance(body, Block) and len(body.stmts) == 1:
                body = body.stmts[0]
            rhs = body.rhs if isinstance(body, Assign) else None
            node, reg = None, None
            if isinstance(rhs, Binary) and rhs.op in ("<<", ">>", "<<<", ">>>"):
                node, reg = rhs, ("bin", id(rhs))
            elif isinstance(rhs, Ident) and rhs.name in shift_wires:
                node, reg = shift_wires[rhs.name], ("ident", id(rhs), rhs.name)
            if node is not None:
                try:
                    self.W.const(node.right)
                    node = None                                   # constant amount: a wire permutation, nothing to share
                except UnsupportedSyntax:
                    pass
            nodes.append(node)
            regs.append(reg)
        if len(set(consts)) != len(consts):
            return {}
        groups: Dict[tuple, dict] = {}
        for node, cond in zip(nodes, conds):
            if node is None or cond is None:
                continue
            key = (repr(node.left), repr(node.right))
            gr = groups.setdefault(key, {"left": [], "right": [], "cache": None})
            gr["left" if node.op in ("<<", "<<<") else "right"].append(cond)
        plan = {}
        for node, cond, reg in zip(nodes, conds, regs):
            if node is None or cond is None:
                continue
            gr = groups[(repr(node.left), repr(node.right))]
            if gr["left"] and gr["right"]:                        # needs both directions to be worth a shared shifter
                plan[reg[1]] = ("bin", gr) if reg[0] == "bin" else ("ident", node, gr, reg[2])
        return plan

    def _shared_shift(self, grp, a, e, left, amt):
        g = self.g
        if grp["cache"] is None:
            dirl = g.OR_many(grp["left"])
            fed = [g.MUX(dirl, x, y) for x, y in zip(a[::-1], a)]
            grp["cache"] = (len(a), shift_var(g, fed, amt, False))
        w, r = grp["cache"]
        if w != len(a):
            return None
        return r[::-1] if left else r

    def _label_cond(self, kind: str, sel: Bits, label, cw: int) -> int:
        g = self.g
        if kind == "case" or not (isinstance(label, Num) and label.value is None):
            return eq_bits(g, sel, self.ev(label, cw))
        text = label.text.split("'", 1)[1]
        base = {"b": 1, "o": 3, "h": 4}.get(text[0].lower())
        if base is None:
            raise UnsupportedSyntax("wildcard in decimal literal")
        digits = text[1:].replace("_", "").lower()
        conds = []
        pos = 0
        for ch in reversed(digits):
            for k in range(base):
                if ch in "xz?":
                    pos += 1
                    continue
                bit = (int(ch, 16) >> k) & 1
                if pos < len(sel):
                    conds.append(sel[pos] if bit else sel[pos] ^ 1)
                pos += 1
        for i in range(pos, len(sel)):
            conds.append(sel[i] ^ 1)          # unsized-high bits are zero
        return g.AND_many(conds)

    # -------------------------------------------------------------- rounds
    def step(self) -> bool:
        """One combinational evaluation round of this instance and its children. True if anything changed."""
        changed = False
        for a in self.assigns:
            env = dict(self.env)
            lw = self._target_width(a.lhs)
            self.store(a.lhs, self.ev(a.rhs, max(self_width(a.rhs, self.W), lw)), env)
            changed |= self._commit(env)
        for blk in self.comb:
            env, _ = self.exec_stmt(blk.body, dict(self.env), None)
            changed |= self._commit(env)
        for inst, ch in self.children:
            for pname, expr in self._connections(inst, ch):
                if expr is None:
                    continue
                if pname in ch.inputs:
                    bits = self.ev(expr, ch.W.sig[pname])
                    if ch.env[pname] != bits:
                        ch.env[pname] = bits
                        changed = True
            changed |= ch.step()
            for pname, expr in self._connections(inst, ch):
                if expr is not None and pname in ch.outputs:
                    env = dict(self.env)
                    self.store(expr, ch.env[pname], env)
                    changed |= self._commit(env)
        return changed

    def _connections(self, inst: Instance, ch: "ModInst"):
        out = []
        for pos, (name, expr) in enumerate(inst.conns):
            pname = name if name is not None else (ch.port_order[pos] if pos < len(ch.port_order) else None)
            if pname is None:
                raise UnsupportedSyntax("too many positional port connections")
            out.append((pname, expr))
        return out

    def _commit(self, env: Dict[str, Bits]) -> bool:
        changed = False
        for k, v in env.items():
            if k in self.regs:
                continue                     # latch outputs are fixed
            if self.env.get(k) != v:
                self.env[k] = v
                changed = True
        return changed

    def finish(self):
        """After convergence: next-state functions of every register (recursively)."""
        for k, blk in enumerate(self.clocked):
            names = self.reg_names[k]
            nb0 = {n: list(self.regs[n]) for n in names}
            env, nb = self.exec_stmt(blk.body, dict(self.env), nb0)
            for n in names:
                for q, nx in zip(self.regs[n], ext(nb[n], len(self.regs[n]))):
                    self.g.set_latch_next(q, nx)
        for _, ch in self.children:
            ch.finish()


class Elaborator:
    def __init__(self, sf: SourceFile):
        self.g = Aig()
        self.modules: Dict[str, Module] = {m.name: m for m in sf.modules}


def elaborate(source, top: str, overrides: Optional[Dict[str, int]] = None, max_rounds: int = 200) -> Aig:
    """Verilog text (or parsed SourceFile) -> AIG for module `top` (hierarchy flattened)."""
    sf = parse_source(source) if isinstance(source, str) else source
    el = Elaborator(sf)
    if top not in el.modules:
        raise UnsupportedSyntax(f"top module '{top}' not found (have: {sorted(el.modules)})")
    root = ModInst(el, el.modules[top], "", overrides or {}, True)
    for _ in range(max_rounds):
        if not root.step():
            break
    else:
        raise UnsupportedSyntax("combinational logic did not converge (combinational loop?)")
    root.finish()
    for n in root.outputs:
        w = root.W.sig[n]
        for i, lit in enumerate(root.env[n]):
            el.g.add_output(root._bitname(n, i, w), lit)
    return el.g


def elaborate_variants(source, top: str, overrides: Optional[Dict[str, int]] = None, max_variants: int = 5,
                       speed: bool = False) -> List[Aig]:
    """Primary elaboration plus functionally identical alternatives built with different arithmetic/comparator
    formulations (add_bits carry form, compress_columns carry form, shared-comparator form). Only the knobs the design
    actually exercises are toggled, so a design without adders or comparisons yields a single AIG. Element 0 is always
    the default elaboration (the reference the flow verifies every chosen variant against).
    speed=True adds the parallel-prefix adder family (Sklansky, Han-Carlson, Brent-Kung, Kogge-Stone) and the tree comparator,
    giving the flow a menu from ripple-small to prefix-fast to pick from by timing budget."""
    global FA_STYLE, CS_STYLE, CMP_STYLE, SHARE_RESOURCES
    sf = parse_source(source) if isinstance(source, str) else source
    save = (FA_STYLE, CS_STYLE, CMP_STYLE, SHARE_RESOURCES)
    names = {"fa": "FA_STYLE", "cs": "CS_STYLE", "cmp": "CMP_STYLE", "share": "SHARE_RESOURCES"}
    default = {"FA_STYLE": "maj", "CS_STYLE": "p", "CMP_STYLE": "xnor", "SHARE_RESOURCES": False}
    alts = {"FA_STYLE": ["prefix", "hc", "bk", "ks"] if speed else ["p"], "CS_STYLE": ["maj"],
            "CMP_STYLE": ["tree"] if speed else ["chain"], "SHARE_RESOURCES": [True]}
    if speed:
        max_variants = max(max_variants, 7)
    try:
        FA_STYLE, CS_STYLE, CMP_STYLE, SHARE_RESOURCES = (default[k] for k in ("FA_STYLE", "CS_STYLE", "CMP_STYLE", "SHARE_RESOURCES"))
        USED_KNOBS.clear()
        base = elaborate(sf, top, overrides)
        used = [names[k] for k in names if k in USED_KNOBS]
        used = [k for k in used if k != "SHARE_RESOURCES"] + [k for k in used if k == "SHARE_RESOURCES"]
        plans = [{k: v} for k in used for v in alts[k]]                 # single-knob variants first
        if len(used) > 1:
            plans += [{used[0]: alts[used[0]][0], used[1]: alts[used[1]][0]}]
        if len(used) > 2:
            plans += [{k: alts[k][0] for k in used}]
        out, seen = [base], {hash((tuple(base.f0), tuple(base.f1)))}
        for plan in plans:
            if len(out) >= max_variants:
                break
            FA_STYLE, CS_STYLE, CMP_STYLE, SHARE_RESOURCES = (default[k] for k in ("FA_STYLE", "CS_STYLE", "CMP_STYLE", "SHARE_RESOURCES"))
            for k, v in plan.items():
                globals()[k] = v
            alt = elaborate(sf, top, overrides)
            h = hash((tuple(alt.f0), tuple(alt.f1)))
            if h not in seen:
                seen.add(h)
                out.append(alt)
        return out
    finally:
        FA_STYLE, CS_STYLE, CMP_STYLE, SHARE_RESOURCES = save
