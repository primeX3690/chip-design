"""Liberty unit normalisation + synthetic multi-corner / multi-unit libraries (stand-ins for GF180MCU / ASAP7 when offline)."""
import importlib.util
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from evohdl.eda.liberty import load_liberty

BASE = ROOT / "libs" / "sky130_hd_usable.lib"
spec = importlib.util.spec_from_file_location("mkl", ROOT / "scripts" / "make_multicorner_lib.py")
mkl = importlib.util.module_from_spec(spec); spec.loader.exec_module(mkl)


def _first_arc_table(lib, cell, kind="cell_rise"):
    c = lib.cells[cell]
    for p in c.pins.values():
        for a in p.arcs:
            if kind in a.tables:
                return a.tables[kind]


@pytest.fixture
def libs(tmp_path=None):
    d = Path(tempfile.mkdtemp())
    src = BASE.read_text()
    out = {"base": load_liberty(BASE)}
    variants = {"ss": dict(tfac_delay=1.45, tfac_trans=1.30, cfac=1.06, afac=1.0),
                "asap7like": dict(tfac_delay=0.22, tfac_trans=0.22, cfac=0.25, afac=0.0125, to_ps_ff=True)}
    for n, kw in variants.items():
        p = d / f"{n}.lib"; p.write_text(mkl.transform(src, **kw)); out[n] = load_liberty(p)
    return out


def test_ps_ff_library_is_normalised_to_ns_pf(libs):
    base, a7 = libs["base"], libs["asap7like"]
    assert a7.source_time_unit == '"1ps"' or "ps" in a7.source_time_unit
    assert a7.time_unit == "1ns" and a7.cap_unit == "1pf"
    cell = "sky130_fd_sc_hd__nand2_1"
    tb, ta = _first_arc_table(base, cell), _first_arc_table(a7, cell)
    # after normalisation the ps/fF file reproduces base x construction factors (delay 0.22, load axis 0.25), NOT 1000x larger numbers
    assert abs(ta.values[2][2] / tb.values[2][2] - 0.22) < 1e-3
    assert abs(ta.idx2[3] / tb.idx2[3] - 0.25) < 1e-3 and abs(ta.idx1[3] / tb.idx1[3] - 1.0) < 1e-3
    pin = next(p for p in a7.cells[cell].pins.values() if p.direction == "input")
    pb = base.cells[cell].pins[pin.name]
    assert abs(pin.capacitance / pb.capacitance - 0.25) < 1e-3
    assert abs(a7.cells[cell].area / base.cells[cell].area - 0.0125) < 1e-6


def test_corner_scaling_reaches_sta(libs):
    from evohdl.eda.elaborate import elaborate_variants
    from evohdl.eda.opt import optimize
    from evohdl.eda.sta import Constraints, analyze
    from evohdl.eda.techmap import techmap
    g = optimize(elaborate_variants((ROOT / "benchmarks/rtl/add16.v").read_text(), "add16")[0].cleanup(), effort=1)
    nl = techmap(g, libs["base"], "area", "add16")
    cons = Constraints(period=5.0, clock_port=nl.clock)
    pb = analyze(nl, libs["base"], cons).min_period
    ps = analyze(nl, libs["ss"], cons).min_period
    pa = analyze(nl, libs["asap7like"], cons).min_period
    assert 1.2 < ps / pb < 1.6          # slow corner is slower by roughly the construction factor
    assert pa < pb * 0.4                # ps/fF library with 0.22x delays: ~0.22x after normalisation (would be ~220x without it)


def test_native_sta_agrees_on_normalised_libs(libs):
    from evohdl.eda import native
    if not native.available():
        pytest.skip("no kernel")
    from evohdl.eda.elaborate import elaborate_variants
    from evohdl.eda.native_sta import analyze_native
    from evohdl.eda.opt import optimize
    from evohdl.eda.sta import Constraints, analyze
    from evohdl.eda.techmap import techmap
    g = optimize(elaborate_variants((ROOT / "benchmarks/rtl/add16.v").read_text(), "add16")[0].cleanup(), effort=1)
    for k in ("ss", "asap7like"):
        nl = techmap(g, libs[k], "area", "add16")
        cons = Constraints(period=2.0, clock_port=nl.clock)
        assert abs(analyze(nl, libs[k], cons).min_period - analyze_native(nl, libs[k], cons).min_period) < 1e-9
