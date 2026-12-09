#!/usr/bin/env python3
"""Synthetic design corpus for training/validating the flow's learned pruning (evohdl.eda.selector).
Families: alu (random op mux), arith expression, comparator bank, bit-count/priority, shifter, random boolean DAG.
Deterministic for a given --seed. Every design is checked to elaborate before it is written."""
import argparse, random, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evohdl.eda.elaborate import elaborate


def alu(r, i):
    w = r.choice([8, 12, 16, 24, 32]); k = r.randint(4, 9)
    pool = ["a + b", "a - b", "a & b", "a | b", "a ^ b", "~a", "a << b[3:0]", "a >> b[3:0]", "{%d'b0, (a < b)}" % (w - 1),
            "{%d'b0, (a == b)}" % (w - 1), "a + b + c", "(a & b) | (~a & c)", "a ^ b ^ c", "b - a"]
    ops = r.sample(pool, k)
    body = "\n".join(f"            4'd{j}: r = {o};" for j, o in enumerate(ops))
    return f"""module d{i} (input wire [{w-1}:0] a, input wire [{w-1}:0] b, input wire [{w-1}:0] c, input wire [3:0] op, output reg [{w-1}:0] r);
    always @* begin
        case (op)
{body}
            default: r = {w}'b0;
        endcase
    end
endmodule
"""


def arith(r, i):
    w = r.choice([6, 8, 12, 16]); n = r.randint(3, 6)
    names = [chr(97 + j) for j in range(n)]
    e = names[0]
    for nm in names[1:]:
        e = f"({e} {r.choice(['+', '-', '+', '^', '&', '|'])} {nm})"
    outs = f"output wire [{w-1}:0] y"
    return f"module d{i} ({', '.join(f'input wire [{w-1}:0] {x}' for x in names)}, {outs});\n    assign y = {e};\nendmodule\n"


def cmpbank(r, i):
    w = r.choice([4, 8, 12, 16, 24]); k = r.randint(1, 3)
    ins = ", ".join(f"input wire [{w-1}:0] a{j}, input wire [{w-1}:0] b{j}" for j in range(k))
    outs = ", ".join(f"output wire eq{j}, output wire lt{j}, output wire gt{j}" for j in range(k))
    body = "\n".join(f"    assign eq{j} = (a{j} == b{j});\n    assign lt{j} = (a{j} < b{j});\n    assign gt{j} = (a{j} > b{j});" for j in range(k))
    return f"module d{i} ({ins}, {outs});\n{body}\nendmodule\n"


def bitcount(r, i):
    w = r.choice([8, 12, 16, 20, 24]); ow = (w).bit_length()
    kind = r.choice(["pop", "prio", "par"])
    if kind == "pop":
        e = " + ".join(f"x[{j}]" for j in range(w))
        return f"module d{i} (input wire [{w-1}:0] x, output wire [{ow-1}:0] c);\n    assign c = {e};\nendmodule\n"
    if kind == "par":
        return f"module d{i} (input wire [{w-1}:0] x, output wire p, output wire a);\n    assign p = ^x;\n    assign a = &x;\nendmodule\n"
    lines = "\n".join(f"        {'if' if j == 0 else 'else if'} (x[{j}]) y = {ow}'d{j};" for j in range(w))
    return f"module d{i} (input wire [{w-1}:0] x, output reg [{ow-1}:0] y);\n    always @* begin\n        y = {ow}'d0;\n{lines}\n    end\nendmodule\n"


def shifter(r, i):
    w = r.choice([8, 16, 32]); sb = (w - 1).bit_length()
    return f"module d{i} (input wire [{w-1}:0] a, input wire [{sb-1}:0] s, input wire dir, output wire [{w-1}:0] y);\n    assign y = dir ? (a >> s) : (a << s);\nendmodule\n"


def boolnet(r, i):
    n = r.randint(8, 24); m = r.randint(2, 6); g = r.randint(30, 160)
    sig = [f"x[{j}]" for j in range(n)]; lines = []
    for j in range(g):
        a, b = r.sample(sig, 2); op = r.choice(["&", "|", "^", "&", "|"]); na, nb = r.choice(["", "~"]), r.choice(["", "~"])
        lines.append(f"    wire t{j} = {na}{a} {op} {nb}{b};"); sig.append(f"t{j}")
    outs = "\n".join(f"    assign y[{j}] = {sig[-1 - j * 3]};" for j in range(m))
    return f"module d{i} (input wire [{n-1}:0] x, output wire [{m-1}:0] y);\n" + "\n".join(lines) + "\n" + outs + "\nendmodule\n"


FAM = [alu, arith, cmpbank, bitcount, shifter, boolnet]
ap = argparse.ArgumentParser(); ap.add_argument("--n", type=int, default=60); ap.add_argument("--seed", type=int, default=1)
ap.add_argument("--out", default=str(ROOT / "corpus")); a = ap.parse_args()
r = random.Random(a.seed); out = Path(a.out); out.mkdir(exist_ok=True)
made = 0; idx = 0
while made < a.n:
    f = FAM[made % len(FAM)]; idx += 1
    src = f(r, f"{a.seed}_{made}") if False else f(r, f"s{a.seed}n{made}")
    try:
        elaborate(src, f"ds{a.seed}n{made}".replace("ds", "d", 1) if False else f"d" + f"s{a.seed}n{made}")
    except Exception as e:                                      # noqa: unsupported random construct -> resample
        continue
    (out / f"d_s{a.seed}n{made}.v").write_text(src); made += 1
print("wrote", made, "designs to", out)
