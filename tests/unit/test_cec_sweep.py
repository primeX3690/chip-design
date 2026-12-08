"""SAT-sweeping CEC: soundness (injected bugs must be caught with a reproducing counterexample) and scale (proofs on 32-bit ALU)."""
import random

from evohdl.eda.aig import Aig
from evohdl.eda.cec import combinational_equiv, sweep_miter
from evohdl.eda.elaborate import elaborate
from evohdl.eda.opt import optimize
from evohdl.paths import REPO_ROOT


def _mutate(g: Aig, victim: int, how: int) -> Aig:
    """Copy of g with ONE gate altered (how 0: complement fanin0, 1: complement fanin1, 2: drop to constant 0)."""
    n = Aig()
    m = {0: 0}
    for name, lit in g.inputs:
        m[lit >> 1] = n.new_input(name)
    for v in range(1, g.size):
        if g.kind[v] != "a":
            continue
        a, b = g.f0[v], g.f1[v]
        la, lb = m[a >> 1] ^ (a & 1), m[b >> 1] ^ (b & 1)
        if v == victim:
            if how == 0:
                la ^= 1
            elif how == 1:
                lb ^= 1
            else:
                m[v] = 0
                continue
        m[v] = n.AND(la, lb)
    for name, lit in g.outputs:
        n.add_output(name, m[lit >> 1] ^ (lit & 1))
    return n


def _differs_by_sim(a: Aig, b: Aig, rounds=64, seed=1) -> bool:
    rng = random.Random(seed)
    for _ in range(rounds):
        ins = {name: rng.getrandbits(64) for name, _ in a.inputs}
        oa, _, _ = a.simulate(ins, {}, 64)
        ob, _, _ = b.simulate(ins, {}, 64)
        if any(oa[k] != ob[k] for k in oa):
            return True
    return False


def test_injected_bugs_are_caught_and_counterexamples_reproduce():
    g = optimize(elaborate((REPO_ROOT / "designs/seed/alu_basic.v").read_text(), "alu_basic").cleanup(), 1)
    rng = random.Random(11)
    ands = [v for v in range(1, g.size) if g.kind[v] == "a"]
    caught = equal = 0
    for _ in range(40):
        bad = _mutate(g, rng.choice(ands), rng.randrange(3))
        r = combinational_equiv(g, bad, 100000)
        assert r.status != "UNKNOWN"
        if r.status == "NOT_EQUIVALENT":
            ra, _, _ = g.simulate(r.counterexample)
            rb, _, _ = bad.simulate(r.counterexample)
            assert any(ra[k] != rb[k] for k in ra)             # the counterexample really distinguishes them
            caught += 1
        else:                                                   # a redundant mutation: must really be equivalent
            assert not _differs_by_sim(g, bad)
            equal += 1
    assert caught >= 20


def test_proves_32bit_alu_raw_vs_optimized():
    g = elaborate((REPO_ROOT / "designs/seed/prime_alu32.v").read_text(), "prime_alu32").cleanup()
    o = optimize(g, 1)
    r = combinational_equiv(g, o, 200000)
    assert r.status == "EQUIVALENT" and r.method.endswith("sat-sweep")


def test_32bit_alu_with_injected_bug_is_refuted():
    g = elaborate((REPO_ROOT / "designs/seed/prime_alu32.v").read_text(), "prime_alu32").cleanup()
    ands = [v for v in range(1, g.size) if g.kind[v] == "a"]
    bad = _mutate(g, ands[len(ands) // 2], 0)
    r = combinational_equiv(g, bad, 100000)
    if r.status == "NOT_EQUIVALENT":
        ra, _, _ = g.simulate(r.counterexample)
        rb, _, _ = bad.simulate(r.counterexample)
        assert any(ra[k] != rb[k] for k in ra)
    else:
        assert r.status == "EQUIVALENT" and not _differs_by_sim(g, bad, 256)
