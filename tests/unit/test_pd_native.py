"""Tests for the native physical-design kernel (placement, routing, extraction, checks)."""
import random

import pytest

from evohdl.eda.benchmarks import BENCHMARKS
from evohdl.eda.flow import run_flow
from evohdl.eda.liberty import load_liberty
from evohdl.eda.sta import Constraints, analyze
from evohdl.paths import REPO_ROOT
from evohdl.pd.check import check_all, parse_def_connectivity, write_def
from evohdl.pd.design import build
from evohdl.pd.extract import extract
from evohdl.pd.place import legalize, place
from evohdl.pd.route import route
from evohdl.pd.tech import Tech

LIB = load_liberty(REPO_ROOT / "libs" / "tiny_generic.lib")


def _netlist(name="adder8"):
    names = list(BENCHMARKS)
    b = BENCHMARKS[name if name in BENCHMARKS else names[0]]
    return run_flow(b.build(), LIB, b.name)["netlist"]


@pytest.fixture(scope="module")
def pnr():
    nl = _netlist()
    d = build(nl, LIB, Tech())
    pl = place(d)
    rt = route(d)
    return nl, d, pl, rt


def test_placement_legal_and_beats_random(pnr):
    nl, d, pl, rt = pnr
    rnd = build(nl, LIB, Tech())
    r = random.Random(7)
    rnd.x = [r.uniform(0, rnd.core_w) for _ in rnd.x]
    rnd.y = [r.uniform(0, rnd.core_rows - 1) for _ in rnd.y]
    legalize(rnd)
    assert d.hpwl() < 0.6 * rnd.hpwl()
    assert check_all(d, rt, nl, LIB, write_def(d, rt))["placement_violations"] == 0


def test_routing_complete_and_connected(pnr):
    nl, d, pl, rt = pnr
    chk = check_all(d, rt, nl, LIB, write_def(d, rt))
    assert rt.failed == [] and rt.overflow == 0
    assert chk["open_nets"] == 0 and chk["clean"]


def test_routed_length_not_below_half_hpwl(pnr):
    nl, d, pl, rt = pnr
    wl_um = sum(rt.net_len_vias(n)[0] for n in rt.paths) * rt.g * d.tech.site_um
    assert wl_um >= 0.5 * d.hpwl() * d.tech.site_um


def test_lvs_lite_detects_a_tampered_def(pnr):
    nl, d, pl, rt = pnr
    txt = write_def(d, rt)
    assert check_all(d, rt, nl, LIB, txt)["lvs_mismatches"] == 0
    comps, nets, _ = parse_def_connectivity(txt)
    victim = next(k for k, v in nets.items() if len(v) >= 3)
    assert f"  - {victim} (" in txt          # the NETS line, not the PINS line
    bad = txt.replace(f"  - {victim} (", f"  - {victim} ( U_FAKE A ) (", 1)
    assert check_all(d, rt, nl, LIB, bad)["lvs_mismatches"] > 0


def test_parasitics_change_timing_and_zero_wire_matches_zero_extra(pnr):
    nl, d, pl, rt = pnr
    cons = Constraints(period=5.0, clock_port=nl.clock)
    par = extract(d, rt, nl, LIB)
    assert all(c >= 0 and w >= 0 for c, w in par.values())
    zero = {n: (0.0, 0.0) for n in par}
    # with zero wire C the load equals pin caps only -> never slower than the flat-estimate run
    assert analyze(nl, LIB, cons, zero).wns >= analyze(nl, LIB, cons).wns - 1e-9
    # heavier wires -> strictly worse or equal timing
    heavy = {n: (c * 50, w * 50) for n, (c, w) in par.items()}
    assert analyze(nl, LIB, cons, heavy).wns <= analyze(nl, LIB, cons, par).wns + 1e-9


def test_default_sta_unchanged_without_parasitics():
    nl = _netlist()
    cons = Constraints(period=3.0, clock_port=nl.clock)
    assert analyze(nl, LIB, cons).wns == analyze(nl, LIB, cons, None).wns


def test_deterministic_with_seed():
    nl = _netlist()
    a, b = build(nl, LIB, Tech()), build(nl, LIB, Tech())
    place(a, seed=3)
    place(b, seed=3)
    assert a.x == b.x and a.y == b.y


def test_congested_tech_still_terminates_and_reports_overflow():
    nl = _netlist()
    t = Tech()
    t.tracks_per_gcell = 1
    d = build(nl, LIB, t)
    place(d)
    rt = route(d, max_iter=3)
    assert rt.overflow >= 0 and rt.iterations <= 3
