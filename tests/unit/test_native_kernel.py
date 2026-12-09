"""C++ kernel tests: every native result is checked against the Python reference implementation or by formal equivalence.
Skipped automatically when the kernel cannot be loaded (no prebuilt .so and no g++)."""
import copy
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from evohdl.eda import native

pytestmark = pytest.mark.skipif(not native.available(), reason="C++ kernel not available")

from evohdl.eda.aig import Aig  # noqa: E402
from evohdl.eda.cec import combinational_equiv  # noqa: E402
from evohdl.eda.elaborate import elaborate  # noqa: E402
from evohdl.eda.liberty import load_liberty  # noqa: E402
from evohdl.eda.netlist import Netlist  # noqa: E402
from evohdl.eda.opt import balance, resub, rewrite  # noqa: E402
from evohdl.eda.partition import partition_aig  # noqa: E402
from evohdl.eda.sta import Constraints, estimate_power  # noqa: E402
from evohdl.eda.techmap import TechMapper  # noqa: E402

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "benchmarks" / "rtl").exists())
LIB = ROOT / "libs" / "sky130_hd_usable.lib"
needs_lib = pytest.mark.skipif(not LIB.exists(), reason="libs/sky130_hd_usable.lib not generated (see fetch_sky130_lib.sh)")


def design(name):
    return elaborate((ROOT / "benchmarks" / "rtl" / f"{name}.v").read_text(), name).cleanup()


@pytest.mark.parametrize("name", ["add16", "mul8", "popcnt16", "prio16"])
def test_passes_match_python_and_are_equivalent(name):
    g = design(name)
    for pn, pf in (("balance", balance), ("rewrite", rewrite), ("resub", resub)):
        ref = pf(g)
        nat = native.run_pass(g, pn)
        assert combinational_equiv(g, nat).status == "EQUIVALENT"
        assert nat.num_ands() <= g.num_ands() + 2          # structural passes never blow a graph up
        if pn != "balance":                                # balance ties are broken differently (CPython set order)
            assert nat.num_ands() == ref.num_ands()


@pytest.mark.parametrize("name", ["add16", "mul8", "mul16", "prio16", "popcnt16"])
def test_optimize_equivalent_and_not_larger(name):
    g = design(name)
    o = native.optimize(g, 2)
    assert o.num_ands() <= g.num_ands()
    r = combinational_equiv(g, o)
    assert r.status == "EQUIVALENT" and r.method.endswith("sat-sweep")


def test_optimize_is_deterministic():
    g = design("mul16")
    a, b = native.optimize(g, 2), native.optimize(g, 2)
    assert (a.f0, a.f1, a.outputs) == (b.f0, b.f1, b.outputs)


def test_optimize_is_thread_safe():
    g = design("mul16")
    ref = native.optimize(g, 2)
    res = [None] * 4

    def work(i):
        res[i] = native.optimize(g, 2)

    th = [threading.Thread(target=work, args=(i,)) for i in range(4)]
    [t.start() for t in th]
    [t.join() for t in th]
    for r in res:
        assert (r.f0, r.f1, r.outputs) == (ref.f0, ref.f1, ref.outputs)


@pytest.mark.parametrize("name", ["add16", "mul8", "mul16"])
def test_cec_catches_mutants_with_reproducible_counterexample(name):
    g = design(name)
    o = native.optimize(g, 2)
    for trial in range(3):
        bad = copy.deepcopy(o)
        ands = [i for i, k in enumerate(bad.kind) if k == "a"]
        v = ands[(trial * 37 + 11) % len(ands)]
        bad.f0[v] ^= 1
        bad._skey = [None] * bad.size
        bad.strash = {}
        r = combinational_equiv(g, bad)
        assert r.status == "NOT_EQUIVALENT"
        ra, _, _ = g.simulate(r.counterexample)
        rb, _, _ = bad.simulate(r.counterexample)
        assert any(ra[k] != rb[k] for k in ra)             # the counterexample really distinguishes the designs
    flip = copy.deepcopy(o)
    n, l = flip.outputs[0]
    flip.outputs[0] = (n, l ^ 1)
    assert combinational_equiv(g, flip).status == "NOT_EQUIVALENT"


@needs_lib
@pytest.mark.parametrize("name", ["add16", "mul8", "popcnt16"])
@pytest.mark.parametrize("objective", ["area", "delay"])
def test_mapper_matches_python_exactly(name, objective):
    lib = load_liberty(str(LIB))
    a = native.optimize(design(name), 2)
    tm = TechMapper(lib, objective)
    nat = native.map_netlist(tm, a, name, "clk")
    os.environ["EVOHDL_NATIVE"] = "0"
    try:
        saved = (native._tried, native._lib)
        native._tried, native._lib = True, None
        ref = TechMapper(lib, objective).map(a, name)
    finally:
        native._tried, native._lib = saved
        os.environ["EVOHDL_NATIVE"] = "1"
    assert abs(nat.area(lib) - ref.area(lib)) < 1e-6 and len(nat.cells) == len(ref.cells)
    assert combinational_equiv(a, nat.to_aig(lib)).status == "EQUIVALENT"


@needs_lib
def test_power_estimate_identical_to_python():
    lib = load_liberty(str(LIB))
    a = native.optimize(design("mul8"), 2)
    nl = native.map_netlist(TechMapper(lib, "area"), a, "mul8", "clk")
    cons = Constraints(period=10.0, clock_port=nl.clock)
    p_nat = estimate_power(nl, lib, cons)
    saved = (native._tried, native._lib)
    native._tried, native._lib = True, None
    try:
        p_py = estimate_power(nl, lib, cons)
    finally:
        native._tried, native._lib = saved
    assert p_nat == p_py


def test_partition_balanced_and_improves_cut():
    g = native.optimize(design("mul16"), 1, 1)
    for k in (2, 4, 8):
        r = partition_aig(g, k)
        assert r.cut < r.initial_cut and r.imbalance < 0.10
        assert sorted(set(r.part.values())) == list(range(k))
    assert partition_aig(g, 4).part == partition_aig(g, 4).part      # deterministic


def test_python_fallback_still_works():
    code = ("import sys; sys.path.insert(0, %r); from evohdl.eda import native; assert not native.available();"
            "from evohdl.eda.elaborate import elaborate; from evohdl.eda.opt import optimize;"
            "g=elaborate(open(%r).read(),'add16').cleanup(); o=optimize(g,1); assert o.num_ands()<=g.num_ands(); print('ok')"
            % (str(ROOT), str(ROOT / "benchmarks" / "rtl" / "add16.v")))
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={**os.environ, "EVOHDL_NATIVE": "0"})
    assert r.returncode == 0 and "ok" in r.stdout, r.stderr[-500:]


# --- skip the whole module when the native kernel is disabled (EVOHDL_NATIVE=0) or cannot be built: these tests exercise the C++ kernel directly
import pytest as _pt_guard  # noqa: E402
from evohdl.eda import native as _native_guard  # noqa: E402
if _native_guard.load() is None:
    _pt_guard.skip("native kernel disabled or unavailable", allow_module_level=True)
