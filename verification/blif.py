"""Minimal BLIF reader/writer (.model .inputs .outputs .names .latch) on the in-repo AIG."""
from evohdl.eda.aig import Aig, FALSE, TRUE


def read_blif(text: str) -> Aig:
    lines = []
    buf = ""
    for raw in text.splitlines():
        s = raw.split("#", 1)[0].rstrip()
        if s.endswith("\\"):
            buf += s[:-1] + " "
            continue
        s, buf = (buf + s).strip(), ""
        if s:
            lines.append(s)
    inputs, outputs, latches, tables, cur, models = [], [], [], {}, None, 0
    for s in lines:
        t = s.split()
        if t[0].startswith("."):
            cur = None
            if t[0] == ".model":
                models += 1
                if models > 1:
                    raise ValueError("hierarchical BLIF is not supported")
            elif t[0] == ".inputs":
                inputs += t[1:]
            elif t[0] == ".outputs":
                outputs += t[1:]
            elif t[0] == ".latch":
                init = int(t[-1]) if len(t) > 3 and t[-1] in "0123" else 0
                latches.append((t[1], t[2], init if init < 2 else 0))
            elif t[0] == ".names":
                if t[-1] in tables:
                    raise ValueError(f"net '{t[-1]}' has two drivers")
                cur = tables[t[-1]] = (t[1:-1], [])
            elif t[0] != ".end":
                raise ValueError(f"unsupported BLIF construct {t[0]}")
        elif cur is not None:
            cur[1].append(("", t[0]) if not cur[0] else (t[0], t[1]))
        else:
            raise ValueError(f"unexpected BLIF line: {s}")
    if not outputs:
        raise ValueError("BLIF has no .outputs")
    g = Aig()
    val = {n: g.new_input(n) for n in inputs}
    for _, q, init in latches:
        val[q] = g.new_latch(q, init)
    for root in outputs + [d for d, _, _ in latches]:
        stack, active = [root], set()
        while stack:                                   # iterative: deep netlists must not hit the recursion limit
            n = stack[-1]
            if n in val:
                stack.pop()
                continue
            if n not in tables:
                raise ValueError(f"net '{n}' is undriven")
            fanin, rows = tables[n]
            todo = [f for f in fanin if f not in val]
            if todo:
                if n in active:
                    raise ValueError(f"combinational loop at '{n}'")
                active.add(n)
                stack += todo
                continue
            acc, phase = FALSE, "1"
            for pat, out in rows:
                if len(pat) != len(fanin):
                    raise ValueError(f"bad cover row for '{n}'")
                phase = out
                term = TRUE
                for ch, f in zip(pat, fanin):
                    if ch != "-":
                        term = g.AND(term, val[f] if ch == "1" else val[f] ^ 1)
                acc = g.AND(acc ^ 1, term ^ 1) ^ 1
            val[n] = acc if phase == "1" else acc ^ 1
            stack.pop()
    for d, q, _ in latches:
        g.set_latch_next(val[q], val[d])
    for o in outputs:
        g.add_output(o, val[o])
    return g


def write_blif(g: Aig, model: str = "top") -> str:
    name = {0: "const0"}
    for n, lit in g.inputs:
        name[lit >> 1] = n
    for l in g.latches:
        name[l["q"] >> 1] = l["name"]
    out = [f".model {model}", ".inputs " + " ".join(n for n, _ in g.inputs),
           ".outputs " + " ".join(n for n, _ in g.outputs), ".names const0"]
    for v in range(1, g.size):
        if g.kind[v] == "a":
            a, b = g.f0[v], g.f1[v]
            name[v] = f"_n{v}"
            out += [f".names {name[a >> 1]} {name[b >> 1]} _n{v}", f"{'0' if a & 1 else '1'}{'0' if b & 1 else '1'} 1"]

    def drive(lit, dst):
        out.extend([f".names {name[lit >> 1]} {dst}", f"{'0' if lit & 1 else '1'} 1"])
    for l in g.latches:
        drive(l["next"], l["name"] + "$next")
        out.append(f".latch {l['name']}$next {l['name']} {l['init']}")
    for n, lit in g.outputs:
        drive(lit, n)
    return "\n".join(out + [".end"]) + "\n"
