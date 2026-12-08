"""Structural choices: expansion helpers, choice-network soundness, class ordering, mapped-netlist equivalence."""
import random

from evohdl.eda.aig import Aig
from evohdl.eda.cec import combinational_equiv
from evohdl.eda.choices import build_choice_network
from evohdl.eda.elaborate import elaborate
from evohdl.eda.liberty import load_liberty
from evohdl.eda.opt import balance, optimize
from evohdl.eda.techmap import FULL, TechMapper, _insert_var, expand_tt
from evohdl.paths import REPO_ROOT

LIB = load_liberty(REPO_ROOT / "libs" / "tiny_generic.lib")


def _tt(fn, n):
    return sum(1 << p for p in range(1 << n) if fn([(p >> i) & 1 for i in range(n)]))


def test_insert_var_and_expand_match_brute_force():
    rng = random.Random(2)
    for _ in range(200):
        fr = tuple(sorted(rng.sample(range(10, 20), rng.randint(1, 4))))
        to = tuple(sorted(set(fr) | set(rng.sample(range(10, 20), rng.randint(0, 3)))))
        if len(to) > 6:
            continue
        tt = rng.getrandbits(1 << len(fr)) & FULL[len(fr)]
        got = expand_tt(tt, fr, to)
        for p in range(1 << len(to)):
            q = sum(((p >> to.index(x)) & 1) << i for i, x in enumerate(fr))
            assert (got >> p) & 1 == (tt >> q) & 1


def test_choice_members_are_functionally_equal_to_their_representative():
    src = open(REPO_ROOT / "designs/seed/alu_basic.v").read()
    raw = elaborate(src, "alu_basic").cleanup()
    opt = optimize(raw, 1)
    net, members, st = build_choice_network([opt, raw, balance(raw)])
    assert st["members"] > 0 and st["unknown"] == 0
    rng = random.Random(4)
    N = 256
    mask = (1 << N) - 1
    ins = {n: rng.getrandbits(N) for n, _ in net.inputs}
    _, _, vals = net.simulate(ins, {}, N)
    for r, lst in members.items():
        for m, p in lst:
            assert vals[m] == vals[r] ^ (mask if p else 0)


def test_mapping_with_choices_is_equivalent_and_not_much_worse():
    for name, f in (("alu_basic", "designs/seed/alu_basic.v"), ("cmp16", "benchmarks/rtl/cmp16.v")):
        raw = elaborate(open(REPO_ROOT / f).read(), name).cleanup()
        opt = optimize(raw, 1)
        net, members, _ = build_choice_network([opt, raw, balance(raw)])
        tm = TechMapper(LIB, "area")
        with_c = tm.map(net, name, members=members)
        assert combinational_equiv(raw, with_c.to_aig(LIB), 100000).status == "EQUIVALENT"
        single = tm.map(opt, name)
        assert with_c.area(LIB) <= single.area(LIB) * 1.15


def test_cyclic_choices_are_broken_not_used():
    # hand-built network where a bogus "member" depends on its own class: the mapper must drop it and stay correct
    g = Aig()
    a, b, c = g.new_input("a"), g.new_input("b"), g.new_input("c")
    x = g.AND(a, b)
    y = g.AND(x, c)
    g.add_output("y", y)
    # claim node x is an alternative implementation of y (it is not, and it is in y's cone): must be rejected/ignored
    tm = TechMapper(LIB, "area")
    nl = tm.map(g, "t", members={y >> 1: [(x >> 1, 0)]})
    ref = Aig()
    ia, ib, ic = ref.new_input("a"), ref.new_input("b"), ref.new_input("c")
    ref.add_output("y", ref.AND(ref.AND(ia, ib), ic))
    assert combinational_equiv(ref, nl.to_aig(LIB), 10000).status == "EQUIVALENT"
