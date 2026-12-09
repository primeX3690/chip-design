"""v10 phase 1: native choice-network builder + choice-class-aware C++ mapper (bit-identical to the Python reference on small designs)."""
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from evohdl.eda import choices, native
from evohdl.eda.aig import Aig, import_aig
from evohdl.eda.elaborate import elaborate_variants
from evohdl.eda.flow import verify
from evohdl.eda.liberty import load_liberty
from evohdl.eda.opt import optimize
from evohdl.eda.techmap import TechMapper

pytestmark = pytest.mark.skipif(not native.available(), reason="C++ kernel not built")
LIB = load_liberty(str(ROOT / "libs" / "sky130_hd_usable.lib"))
SUITE = {b["name"]: b for b in json.loads((ROOT / "benchmarks" / "suite.json").read_text())["benchmarks"]}


def _variants(name):
    b = SUITE[name]
    src = "\n".join((ROOT / f).read_text() for f in b["files"])
    return [v.cleanup() for v in elaborate_variants(src, b["top"])]


def _farm(vs0, k):
    out = []
    for j in range(len(vs0)):
        g = Aig()
        maps = [{nm: g.new_input(f"c{i}_{nm}") for nm, _ in vs0[0].inputs} for i in range(k)]
        for i in range(k):
            _, o, _ = import_aig(g, vs0[j], maps[i])
            for nm, _ in vs0[0].outputs:
                g.add_output(f"c{i}_{nm}", o[nm])
        out.append(g.cleanup())
    return out


def _python_map(tm, g, name, members):
    keep = native.available
    native.available = lambda: False
    try:
        return tm.map(g, name, members=members)
    finally:
        native.available = keep


@pytest.mark.parametrize("name", ["mul8", "alu_basic", "prime_alu32", "epfl_router"])
def test_native_choice_builder_is_identical_to_python_reference(name):
    vs = _variants(name)
    gp, mp, _ = choices.build_choice_network_py(vs)
    gn, mn, st = native.build_choice_network(vs)
    assert gp.f0 == gn.f0 and gp.f1 == gn.f1 and gp.kind == gn.kind and gp.outputs == gn.outputs
    assert mp == mn and st["engine"] == "native"


@pytest.mark.parametrize("objective", ["area", "delay"])
def test_class_aware_mapper_matches_python_mapper(objective):
    vs = _farm(_variants("prime_alu32"), 3)                      # ~7k ANDs per variant, hundreds of real choice classes
    net, members, _ = native.build_choice_network(vs)
    assert sum(len(v) for v in members.values()) > 100
    nl_py = _python_map(TechMapper(LIB, objective), net, "m", members)
    nl_c = TechMapper(LIB, objective).map(net, "m", members=members)
    assert abs(nl_py.area(LIB) - nl_c.area(LIB)) < 1e-6 and len(nl_py.cells) == len(nl_c.cells)
    assert Counter(c.type for c in nl_py.cells) == Counter(c.type for c in nl_c.cells)
    assert verify(vs[0], nl_c.to_aig(LIB), 20000).status == "EQUIVALENT"


def test_choice_cycles_through_member_edges_are_broken_not_fatal():
    """v9 raised 'combinational cycle in the representative network' on farms of real variants (both mappers); now the latest member edge
    on the cycle is dropped (identically in Python and C++)."""
    vs = _farm(_variants("prime_alu32"), 5)
    net, members, _ = native.build_choice_network(vs)
    nl_c = TechMapper(LIB, "area").map(net, "m", members=members)
    nl_py = _python_map(TechMapper(LIB, "area"), net, "m", members)
    assert abs(nl_py.area(LIB) - nl_c.area(LIB)) < 1e-6
    best_single = min(TechMapper(LIB, "area").map(v, "m").area(LIB) for v in vs)
    assert nl_c.area(LIB) < best_single                           # choices actually help (measured -3.9 %)


def test_no_node_cap_and_flow_dispatch(monkeypatch):
    vs = _farm(_variants("prime_alu32"), 8)
    assert vs[0].num_ands() > 12000                               # the old Python cap
    g, members, st = choices.build_choice_network(vs)             # dispatcher -> native
    assert st.get("engine") == "native" and members
    nl = TechMapper(LIB, "area").map(g, "m", members=members)
    assert verify(vs[0], nl.to_aig(LIB), 20000).status == "EQUIVALENT"


def test_python_fallback_when_native_disabled(monkeypatch):
    """EVOHDL_NATIVE=0 semantics: the dispatcher and the mapper take the pure-Python reference paths."""
    vs = _variants("mul8")
    monkeypatch.setattr(native, "available", lambda: False)
    g, members, st = choices.build_choice_network(vs)
    assert "engine" not in st and members
    nl = TechMapper(LIB, "area").map(g, "m", members=members)
    assert verify(vs[0], nl.to_aig(LIB), 20000).status == "EQUIVALENT"


def test_cpp_selftest_includes_choice_checks():
    r = subprocess.run(["sh", str(ROOT / "native" / "selftest.sh"), "200000"], capture_output=True, text=True)
    assert "SELFTEST OK" in r.stdout and "choices:" in r.stdout, r.stdout + r.stderr


# --- skip the whole module when the native kernel is disabled (EVOHDL_NATIVE=0) or cannot be built: these tests exercise the C++ kernel directly
import pytest as _pt_guard  # noqa: E402
from evohdl.eda import native as _native_guard  # noqa: E402
if _native_guard.load() is None:
    _pt_guard.skip("native kernel disabled or unavailable", allow_module_level=True)
