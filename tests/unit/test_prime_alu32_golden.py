"""prime_alu32 (original seed RTL) vs an independent Python golden model, via the native elaborator + AIG simulation."""
import random

from evohdl.eda.elaborate import elaborate
from evohdl.paths import REPO_ROOT

M = 0xFFFFFFFF


def gold(a, b, op):
    sh = b & 31
    sa = a - (1 << 32) if a >> 31 else a
    sb = b - (1 << 32) if b >> 31 else b
    sub = op in (1, 5, 6)
    s = a + ((b ^ M) if sub else b) + (1 if sub else 0)
    sm = s & M
    r = {0: sm, 1: sm, 2: a & b, 3: a | b, 4: a ^ b, 5: int(sa < sb), 6: int(a < b), 7: (a << sh) & M, 8: a >> sh,
         9: (sa >> sh) & M, 10: (~(a | b)) & M, 11: b}.get(op, 0)
    c = (s >> 32) & 1 if op in (0, 1) else 0
    ov = 0
    if op == 0:
        ov = int(((a >> 31) == (b >> 31)) and ((sm >> 31) != (a >> 31)))
    if op == 1:
        ov = int(((a >> 31) != (b >> 31)) and ((sm >> 31) != (a >> 31)))
    return r, int(r == 0), c, ov


def test_prime_alu32_matches_golden_model():
    g = elaborate((REPO_ROOT / "designs" / "seed" / "prime_alu32.v").read_text(), "prime_alu32")
    rng = random.Random(5)
    special = [0, M, 1, 0x80000000, 0x7FFFFFFF]
    N = 2000
    vecs = [(rng.getrandbits(32) if rng.random() < .8 else rng.choice(special),
             rng.getrandbits(32) if rng.random() < .8 else rng.choice(special + [31, 32]),
             rng.randrange(0, 13)) for _ in range(N)]
    ins = {}
    for i in range(32):
        ins[f"a[{i}]"] = sum(((v[0] >> i) & 1) << k for k, v in enumerate(vecs))
        ins[f"b[{i}]"] = sum(((v[1] >> i) & 1) << k for k, v in enumerate(vecs))
    for i in range(4):
        ins[f"op[{i}]"] = sum(((v[2] >> i) & 1) << k for k, v in enumerate(vecs))
    outs, _, _ = g.simulate(ins, {}, N)
    for k, (a, b, op) in enumerate(vecs):
        r = sum(((outs[f"result[{i}]"] >> k) & 1) << i for i in range(32))
        got = (r, (outs["zero"] >> k) & 1, (outs["carry"] >> k) & 1, (outs["overflow"] >> k) & 1)
        assert got == gold(a, b, op), (hex(a), hex(b), op)
