"""v9: packed AIG, determinism fix, C++ STA/sizing, Pareto sweep, acyclic multilevel partition, partitioned scale flow."""
import copy
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from evohdl.eda import native, sizing
from evohdl.eda.elaborate import elaborate_variants
from evohdl.eda.liberty import load_liberty
from evohdl.eda.opt import optimize
from evohdl.eda.sta import Constraints, analyze
from evohdl.eda.techmap import techmap, TechMapper

pytestmark = pytest.mark.skipif(not native.available(), reason="C++ kernel not built")
LIB = load_liberty(str(ROOT / "libs" / "sky130_hd_usable.lib"))


def _mapped(path, top, objective="area", speed=False):
    fam = sizing.drive_families(LIB)
    ml = LIB.without([n for names in fam.values() for n in names[1:]]) if objective == "delay" else LIB
    g = optimize(elaborate_variants((ROOT / path).read_text(), top, speed=speed)[0].cleanup(), effort=2)
    return g, techmap(g, ml, objective, top)


def test_cpp_selftest_packed_aig():
    """open-addressing strash, exact LIFO rollback, <= 16 bytes/node at 1M and 10M nodes (standalone C++ test)."""
    r = subprocess.run(["sh", str(ROOT / "native" / "selftest.sh"), "3000000"], capture_output=True, text=True)
    assert "SELFTEST OK" in r.stdout, r.stdout + r.stderr


@pytest.mark.parametrize("path,top", [("benchmarks/rtl/mul8.v", "mul8"), ("benchmarks/rtl/add32.v", "add32"),
                                      ("designs/seed/counter_4bit.v", "counter_4bit"), ("designs/seed/mult_seq8.v", "mult_seq8")])
def test_cpp_sta_matches_python_sta(path, top):
    from evohdl.eda.native_sta import analyze_native
    _, nl = _mapped(path, top)
    for period in (5.0, 0.8):
        cons = Constraints(period=period, clock_port=nl.clock)
        ref, nat = analyze(nl, LIB, cons), analyze_native(nl, LIB, cons)
        assert abs(ref.wns - nat.wns) < 1e-9 and abs(ref.tns - nat.tns) < 1e-7 and abs(ref.min_period - nat.min_period) < 1e-9
        assert nat.endpoints == len(ref.endpoints)


def test_python_greedy_sizer_now_swaps_and_cpp_matches_it():
    """v8 bug: the Python sizer keyed stage delays by cell TYPE and looked them up by INSTANCE -> it never swapped anything."""
    from evohdl.eda.native_sta import size_native
    _, nl0 = _mapped("benchmarks/rtl/sad4.v", "sad4", "delay", speed=True)
    cons = Constraints(period=5.0, clock_port=nl0.clock)
    a = copy.deepcopy(nl0); info_py = sizing.size_for_timing_py(a, LIB, cons)
    b = copy.deepcopy(nl0); info_c = size_native(b, LIB, cons, mode="greedy")
    assert info_py["swaps"] > 0
    assert info_c["swaps"] == info_py["swaps"] and abs(info_c["min_period_after"] - info_py["min_period_after"]) < 1e-9


def test_lagrangian_sizing_never_worse_and_meets_reachable_target():
    from evohdl.eda.native_sta import size_native
    _, nl0 = _mapped("benchmarks/rtl/sad4.v", "sad4", "delay", speed=True)
    cons = Constraints(period=5.0, clock_port=nl0.clock)
    base = analyze(nl0, LIB, cons).min_period
    n = copy.deepcopy(nl0); info = size_native(n, LIB, cons)
    rep = analyze(n, LIB, cons)
    assert rep.min_period <= base + 1e-9 and abs(rep.min_period - info["min_period_after"]) < 1e-9
    # a reachable target is met, and with no more area than the unconstrained minimum-period solution
    T = (base + rep.min_period) / 2
    n2 = copy.deepcopy(nl0); info2 = size_native(n2, LIB, cons, target=T)
    assert info2["target_met"] and analyze(n2, LIB, cons).min_period <= T + 1e-9
    assert info2["area_after"] <= info["area_after"] + 1e-6


def test_sizing_preserves_function():
    from evohdl.eda.native_sta import size_native
    from evohdl.eda.flow import verify
    g, nl0 = _mapped("benchmarks/rtl/add32.v", "add32", "delay", speed=True)
    n = copy.deepcopy(nl0); size_native(n, LIB, Constraints(period=5.0, clock_port=n.clock))
    assert verify(g, n.to_aig(LIB)).status == "EQUIVALENT"


def test_pareto_sweep_trades_area_for_delay():
    from evohdl.eda.pareto import pareto_sweep
    fam = sizing.drive_families(LIB)
    ml = LIB.without([n for names in fam.values() for n in names[1:]])
    g = optimize(elaborate_variants((ROOT / "benchmarks/rtl/mul8.v").read_text(), "mul8", speed=True)[0].cleanup(), effort=2)
    pts = pareto_sweep(g, ml, slacks=(0.0, 0.2, 0.4))
    assert pts[1].area < pts[0].area * 0.95            # relaxed required time -> real area saving
    assert pts[0].nominal_dreq == pts[0].nominal_dmin and pts[2].nominal_dreq > pts[0].nominal_dmin


def _acyclic_ok(f0, f1, blk):
    ands = np.flatnonzero(blk >= 0)
    for fan in (f0[ands] >> 1, f1[ands] >> 1):
        m = blk[fan] >= 0
        if np.any(blk[fan[m]] > blk[ands][m]):
            return False
    return True


@pytest.mark.parametrize("kind,n", [("multiplier", 30000), ("adder_tree", 30000)])
def test_multilevel_partition_is_acyclic_balanced_and_beats_contiguous(kind, n):
    from evohdl.eda.gen_designs import target_ands
    from evohdl.eda.partition import partition_aig_ml
    g = target_ands(kind, n)[0]()
    r = partition_aig_ml(g, 4)
    nat = native.to_native(g); _, k, f0, f1, *_ = native.export_arrays(nat)
    blk = np.full(len(k), -1, np.int32)
    for v, b in r.part.items():
        blk[v] = b
    assert _acyclic_ok(f0, f1, blk)
    assert r.imbalance < 0.2 and r.cut < r.initial_cut
    r2 = partition_aig_ml(g, 4)
    assert r2.part == r.part                            # deterministic


def test_scale_flow_dedup_and_compositional_lec():
    from evohdl.eda.gen_designs import gen_mac_farm, gen_multiplier
    from evohdl.eda.scale import run_scale_flow
    r = run_scale_flow(gen_mac_farm(6, 8), LIB, "farm", max_block_ands=20000, verify="both")
    assert r["blocks"] == 6 and r["unique_blocks"] == 1                       # 6 identical instances -> synthesised once
    assert r["block_lec"] == "EQUIVALENT" and r["global_lec"] == "EQUIVALENT" and r["bytes_per_node"] <= 16.0
    r = run_scale_flow(gen_multiplier(24), LIB, "mul24", max_block_ands=1500, verify="both")      # one component, cut by the partitioner
    assert r["blocks"] >= 3 and r["verified"] == "EQUIVALENT"


def test_scale_flow_is_deterministic_and_jobs_independent():
    from evohdl.eda.gen_designs import gen_multiplier
    from evohdl.eda.scale import run_scale_flow

    def sig(jobs):
        r = run_scale_flow(gen_multiplier(20), LIB, "m", max_block_ands=1200, jobs=jobs, verify="none")
        return sorted((c.type, tuple(sorted(c.pins.items()))) for c in r["netlist"].cells)
    assert sig(1) == sig(1) == sig(2)


def test_maplib_cache_keyed_by_content_not_name():
    """v8 reused the first library's per-function picks for every jittered copy (history-dependent results)."""
    from evohdl.eda.native import _maplib_key
    from evohdl.eda.flow import _noisy_lib
    tm1, tm2 = TechMapper(LIB, "area"), TechMapper(_noisy_lib(LIB, 1001, 0.15), "area")
    assert _maplib_key(tm1) != _maplib_key(tm2) and _maplib_key(tm1) == _maplib_key(TechMapper(LIB, "area"))


def test_flow_result_independent_of_history_and_jobs():
    """Same design twice in one process, with a different design in between, and with jobs=1 vs 2: identical netlist."""
    from evohdl.eda.flow import run_flow
    def run(path, top, jobs):
        vs = elaborate_variants((ROOT / path).read_text(), top)
        r = run_flow(vs[0], LIB, top, 2, "area", 5.0, alts=vs[1:], jobs=jobs)
        return r["area"], sorted((c.type, tuple(sorted(c.pins.items()))) for c in r["netlist"].cells)
    a = run("benchmarks/rtl/mul8.v", "mul8", 1)
    run("benchmarks/rtl/add16.v", "add16", 1)
    assert run("benchmarks/rtl/mul8.v", "mul8", 1) == a
    assert run("benchmarks/rtl/mul8.v", "mul8", 2) == a


def test_cutpoint_lec_is_formal_and_catches_wiring_bugs():
    """verify='cutpoint' proves the stitched netlist with SAT (no simulation) and rejects a single mis-wired leaf."""
    from evohdl.eda.gen_designs import gen_multiplier
    from evohdl.eda.scale import run_scale_flow
    r = run_scale_flow(gen_multiplier(24), LIB, "m", max_block_ands=1500, verify="cutpoint")
    assert r["blocks"] >= 3 and r["verified"] == "EQUIVALENT" and r["stitch_sim"] == "FORMAL_EQUIVALENT"
    assert r["cutpoint"]["cut_points"] > 100

    def tamper(nl):                                   # swap two input nets of one cell that reads a block-boundary signal
        for c in nl.cells:
            if c.name.startswith("U") and len(c.pins) >= 3 and any(n.startswith("b") and "_" in n for n in c.pins.values()):
                ins = [p for p in LIB.cells[c.type].input_pins]
                if len(ins) >= 2 and c.pins[ins[0]] != c.pins[ins[1]]:
                    c.pins[ins[0]], c.pins[ins[1]] = c.pins[ins[1]], c.pins[ins[0]]
                    if c.type.split("__")[1].startswith(("nand", "nor", "and", "or", "xor", "xnor")) is False:
                        break
                    c.pins[ins[0]] = "1'b0"
                    return
    bad = run_scale_flow(gen_multiplier(24), LIB, "m", max_block_ands=1500, verify="cutpoint", _tamper=tamper)
    assert bad["verified"] != "EQUIVALENT"


# --- skip the whole module when the native kernel is disabled (EVOHDL_NATIVE=0) or cannot be built: these tests exercise the C++ kernel directly
import pytest as _pt_guard  # noqa: E402
from evohdl.eda import native as _native_guard  # noqa: E402
if _native_guard.load() is None:
    _pt_guard.skip("native kernel disabled or unavailable", allow_module_level=True)
