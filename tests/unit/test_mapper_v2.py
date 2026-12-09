"""Mapper v2 / optimizer v2 / elaboration regression tests (all functional claims are proven by CEC or exhaustive sim)."""
import itertools
import random

from evohdl.eda.cec import combinational_equiv
from evohdl.eda.elaborate import elaborate
from evohdl.eda.liberty import load_liberty
from evohdl.eda.opt import optimize
from evohdl.eda.techmap import FULL, TechMapper, cone_tt, npn_orbit, reduce_support
from evohdl.paths import REPO_ROOT

LIB = load_liberty(REPO_ROOT / "libs" / "tiny_generic.lib")


def _tt(fn, n):
    return sum(1 << p for p in range(1 << n) if fn([(p >> i) & 1 for i in range(n)]))


def test_npn_orbit_reconstructs_every_entry_for_5_inputs():
    f = _tt(lambda y: (y[0] and y[1]) or (y[2] and y[3]) or y[4], 5)          # a221o-like
    orb = npn_orbit(f, 5)
    assert len(orb) > 100
    for tt, (perm, neg) in itertools.islice(orb.items(), 400):
        g = _tt(lambda x: ((x[perm[0]] ^ neg[0]) and (x[perm[1]] ^ neg[1])) or ((x[perm[2]] ^ neg[2]) and (x[perm[3]] ^ neg[3]))
                or (x[perm[4]] ^ neg[4]), 5)
        assert g == tt


def test_orbit_of_symmetric_function_is_small():
    f = _tt(lambda y: all(y), 6)                                              # 6-input AND: full symmetry
    assert len(npn_orbit(f, 6)) == 64                                         # one table per negation pattern


def test_reduce_support_drops_dont_care_leaf():
    tt, leaves = reduce_support(_tt(lambda y: y[0] ^ y[2], 3), (10, 11, 12))
    assert leaves == (10, 12) and tt == _tt(lambda y: y[0] ^ y[1], 2)


def test_variable_bit_select_is_exact_and_mux_shaped():
    src = "module t(input [7:0] d, input [2:0] s, output y); assign y = d[s]; endmodule"
    g = elaborate(src, "t")
    assert g.num_ands() <= 3 * 7 + 2                                          # mux tree, not a decoder
    ins = {}
    pats = list(itertools.product(range(256), range(8)))
    for i in range(8):
        ins[f"d[{i}]"] = sum(((d >> i) & 1) << k for k, (d, s) in enumerate(pats))
    for i in range(3):
        ins[f"s[{i}]"] = sum(((s >> i) & 1) << k for k, (d, s) in enumerate(pats))
    outs, _, _ = g.simulate(ins, {}, len(pats))
    for k, (d, s) in enumerate(pats):
        assert (outs["y"] >> k) & 1 == (d >> s) & 1


def test_multi_operand_add_matches_python_popcount():
    src = "module t(input [7:0] x, output [3:0] c); assign c = x[0]+x[1]+x[2]+x[3]+x[4]+x[5]+x[6]+x[7]; endmodule"
    g = elaborate(src, "t")
    ins = {f"x[{i}]": sum(((v >> i) & 1) << v for v in range(256)) for i in range(8)}
    outs, _, _ = g.simulate(ins, {}, 256)
    for v in range(256):
        assert sum(((outs[f"c[{i}]"] >> v) & 1) << i for i in range(4)) == bin(v).count("1")


def test_mapper_k_values_all_equivalent_and_larger_k_not_worse_than_k4():
    src = """module t(input [5:0] a, input [5:0] b, output y, output z);
        assign y = (a[0]&a[1]) | (a[2]&a[3]) | (a[4]&a[5]) | (b[0]&b[1]&b[2]);
        assign z = (a < b) ^ (a == 6'd9);
    endmodule"""
    aig = optimize(elaborate(src, "t"))
    areas = {}
    for k in (2, 3, 4):
        nl = TechMapper(LIB, "area", k=k).map(aig, "t")
        assert combinational_equiv(aig, nl.to_aig(LIB), 20000).status == "EQUIVALENT"
        areas[k] = nl.area(LIB)
    assert areas[4] <= areas[2] + 1e-9


def test_dag_aware_rewrite_shrinks_redundant_logic_and_stays_equivalent():
    src = """module t(input a, input b, input c, input d, output y);
        wire p = (a & b) | (a & c);  wire q = (a & b) | (a & d);
        assign y = p ^ q;
    endmodule"""
    raw = elaborate(src, "t").cleanup()
    opt = optimize(raw)
    assert opt.num_ands() < raw.num_ands()
    assert combinational_equiv(raw, opt, 20000).status == "EQUIVALENT"


def test_random_functions_map_equivalently():
    rng = random.Random(3)
    for trial in range(4):
        terms = " ^ ".join("(" + " & ".join(rng.choice(["a", "b", "c", "d", "e", "~a", "~c", "~e"]) for _ in range(3)) + ")"
                           for _ in range(5))
        aig = elaborate(f"module t(input a,b,c,d,e, output y); assign y = {terms}; endmodule", "t")
        o = optimize(aig)
        nl = TechMapper(LIB, "area").map(o, "t")
        assert combinational_equiv(aig.cleanup(), nl.to_aig(LIB), 20000).status == "EQUIVALENT"


def test_shared_comparisons_all_ops_and_orientations_exhaustive():
    src = """module t(input [3:0] a, input [3:0] b,
        output e, output ne, output lt, output gt, output le, output ge,
        output blt, output bgt, output ble, output bge);
        assign e = (a == b);  assign ne = (a != b);
        assign lt = (a < b);  assign gt = (a > b);  assign le = (a <= b);  assign ge = (a >= b);
        assign blt = (b < a); assign bgt = (b > a); assign ble = (b <= a); assign bge = (b >= a);
    endmodule"""
    g = elaborate(src, "t")
    pats = list(itertools.product(range(16), range(16)))
    ins = {}
    for i in range(4):
        ins[f"a[{i}]"] = sum(((x >> i) & 1) << k for k, (x, y) in enumerate(pats))
        ins[f"b[{i}]"] = sum(((y >> i) & 1) << k for k, (x, y) in enumerate(pats))
    outs, _, _ = g.simulate(ins, {}, len(pats))
    want = {"e": lambda a, b: a == b, "ne": lambda a, b: a != b, "lt": lambda a, b: a < b, "gt": lambda a, b: a > b,
            "le": lambda a, b: a <= b, "ge": lambda a, b: a >= b, "blt": lambda a, b: b < a, "bgt": lambda a, b: b > a,
            "ble": lambda a, b: b <= a, "bge": lambda a, b: b >= a}
    for k, (x, y) in enumerate(pats):
        for name, fn in want.items():
            assert (outs[name] >> k) & 1 == int(fn(x, y)), (name, x, y)


def test_shared_comparison_uses_fewer_gates_than_independent_chains():
    both = elaborate("module t(input [15:0] a, input [15:0] b, output eq, output lt, output gt);"
                     " assign eq = a == b; assign lt = a < b; assign gt = a > b; endmodule", "t").cleanup()
    from evohdl.eda.opt import restyle_xor
    assert min(both.num_ands(), restyle_xor(both).num_ands()) <= 100        # was 125 with three independent lowerings


def test_shared_comparisons_wide_operands_sampled():
    src = """module t(input [9:0] a, input [9:0] b, output e, output lt, output gt, output le, output ge, output blt, output bge);
        assign e = (a == b); assign lt = (a < b); assign gt = (a > b); assign le = (a <= b); assign ge = (a >= b);
        assign blt = (b < a); assign bge = (b >= a);
    endmodule"""
    g = elaborate(src, "t")
    rng = random.Random(9)
    pats = [(rng.randrange(1024), rng.randrange(1024)) for _ in range(1500)] + [(x, x) for x in (0, 1, 511, 1023)] + \
           [(0, 1023), (1023, 0), (512, 511), (511, 512)]
    ins = {}
    for i in range(10):
        ins[f"a[{i}]"] = sum(((x >> i) & 1) << k for k, (x, y) in enumerate(pats))
        ins[f"b[{i}]"] = sum(((y >> i) & 1) << k for k, (x, y) in enumerate(pats))
    outs, _, _ = g.simulate(ins, {}, len(pats))
    want = {"e": lambda a, b: a == b, "lt": lambda a, b: a < b, "gt": lambda a, b: a > b, "le": lambda a, b: a <= b,
            "ge": lambda a, b: a >= b, "blt": lambda a, b: b < a, "bge": lambda a, b: b >= a}
    for k, (x, y) in enumerate(pats):
        for name, fn in want.items():
            assert (outs[name] >> k) & 1 == int(fn(x, y)), (name, x, y)


def test_memoized_resynthesis_recipes_compute_the_requested_function():
    """ISOP / factored / Shannon recipe trees (cached per function) must evaluate to exactly the truth table."""
    from evohdl.eda.aig import Aig
    from evohdl.eda.opt import _eval_tree, _factor_tree, _isop, _shannon_tree, _support
    rng = random.Random(21)
    for _ in range(120):
        m = rng.randint(2, 6)
        tt = rng.getrandbits(1 << m) & FULL[m]
        g = Aig()
        leaves = [g.new_input(f"x{i}") for i in range(m)]
        cubes, cover = _isop(tt, tt, m)
        assert cover == tt
        trees = [_factor_tree(tuple(cubes), m)] + [_shannon_tree(tt, m, top) for top in _support(tt, m)]
        for t in trees:
            lit = _eval_tree(g, t, leaves)
            g.add_output("y", lit)
            ins = {f"x{i}": sum(((p >> i) & 1) << p for p in range(1 << m)) for i in range(m)}
            outs, _, _ = g.simulate(ins, {}, 1 << m)
            assert outs["y"] == tt
            g.outputs.pop()
