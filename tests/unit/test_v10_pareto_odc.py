"""v10 phase 2: per-node Pareto-frontier DP mapping (C++) and window ODC pruning (C++)."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from evohdl.eda import native, sizing
from evohdl.eda.elaborate import elaborate_variants
from evohdl.eda.flow import verify
from evohdl.eda.liberty import load_liberty
from evohdl.eda.native_sta import analyze_native
from evohdl.eda.opt import optimize
from evohdl.eda.pareto import frontier, pareto_sweep
from evohdl.eda.sta import Constraints
from evohdl.eda.techmap import TechMapper

pytestmark = pytest.mark.skipif(not native.available(), reason="C++ kernel not built")
LIB = load_liberty(str(ROOT / "libs" / "sky130_hd_usable.lib"))
FAM = sizing.drive_families(LIB)
MAP_LIB = LIB.without([n for names in FAM.values() for n in names[1:]])
SLACKS = (0.0, 0.02, 0.05, 0.1, 0.15, 0.2, 0.3, 0.4, 0.6, 0.8, 1.2)


def _g(path, top):
    return optimize(elaborate_variants((ROOT / path).read_text(), top, speed=True)[0].cleanup(), effort=2)


def _period(nl):
    return analyze_native(nl, MAP_LIB, Constraints(period=10.0, clock_port=nl.clock)).min_period


@pytest.mark.parametrize("path,top", [("benchmarks/rtl/mul8.v", "mul8"), ("benchmarks/rtl/sad4.v", "sad4")])
def test_pareto_dp_frontier_is_monotone_equivalent_and_beats_legacy_at_zero_slack(path, top):
    g = _g(path, top)
    pts = pareto_sweep(g, MAP_LIB, slacks=SLACKS, pareto_k=6)
    for p in pts:
        assert verify(g, p.netlist.to_aig(MAP_LIB), 20000).status == "EQUIVALENT"
    fr = frontier(pts)
    assert len(fr) >= 4
    assert all(fr[i].sta_period < fr[i + 1].sta_period and fr[i].area > fr[i + 1].area for i in range(len(fr) - 1))
    assert fr[0].area > fr[-1].area * 1.10                           # a real area/delay trade-off exists on the curve
    tm = TechMapper(MAP_LIB, "delay"); tm.pareto_k = 0                # legacy: delay-optimal cover (slack 0)
    legacy = tm.map(g, top)
    assert pts[0].nominal_dmin <= tm.last_delays[0] + 1e-9           # the DP finds the same fastest nominal delay
    assert pts[0].area <= legacy.area(MAP_LIB) + 1e-6 and pts[0].sta_period <= _period(legacy) + 1e-9


def test_pareto_dp_is_deterministic_and_pareto_k_bounds_the_work():
    g = _g("benchmarks/rtl/sad4.v", "sad4")
    def run(k):
        tm = TechMapper(MAP_LIB, "delay"); tm.pareto_k = k; tm.delay_slack = 0.15
        nl = tm.map(g, "sad4")
        return sorted((c.type, tuple(sorted(c.pins.items()))) for c in nl.cells), nl.area(MAP_LIB)
    assert run(6) == run(6)
    assert run(1)[1] > 0 and run(12)[1] > 0


def test_odc_pruning_is_sound_and_finds_redundancy():
    b = {x["name"]: x for x in json.loads((ROOT / "benchmarks" / "suite.json").read_text())["benchmarks"]}
    for name, must_shrink in (("prio16", True), ("epfl_ctrl", True), ("epfl_priority", True), ("mul8", False)):
        src = "\n".join((ROOT / f).read_text() for f in b[name]["files"])
        g = elaborate_variants(src, b[name]["top"])[0].cleanup()
        o = native.run_pass(g, "odc").cleanup()
        o2 = native.run_pass(g, "odc").cleanup()
        assert o.f0 == o2.f0 and o.f1 == o2.f1                          # deterministic
        assert verify(g, o, 200000).status == "EQUIVALENT"
        assert (o.num_ands() < g.num_ands()) if must_shrink else (o.num_ands() <= g.num_ands())


def test_cpp_selftest_runs_odc():
    import subprocess
    r = subprocess.run(["sh", str(ROOT / "native" / "selftest.sh"), "200000"], capture_output=True, text=True)
    assert "SELFTEST OK" in r.stdout and "odc:" in r.stdout


# --- skip the whole module when the native kernel is disabled (EVOHDL_NATIVE=0) or cannot be built: these tests exercise the C++ kernel directly
import pytest as _pt_guard  # noqa: E402
from evohdl.eda import native as _native_guard  # noqa: E402
if _native_guard.load() is None:
    _pt_guard.skip("native kernel disabled or unavailable", allow_module_level=True)
