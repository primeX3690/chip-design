from pathlib import Path

import pytest

from evohdl.eda import native
from evohdl.eda.cli import main
from evohdl.eda.dft_scan import insert
from evohdl.eda.liberty import load_liberty
from evohdl.eda.native_sta import analyze_native
from evohdl.eda.netlist import Netlist
from evohdl.eda.phys_aware import estimate_wires, read_def, read_spef
from evohdl.eda.retiming import retime
from evohdl.eda.sta import Constraints, analyze


ROOT = Path(__file__).resolve().parents[2]


def library():
    return load_liberty(ROOT / "libs/tiny_generic.lib")


@pytest.mark.skipif(not native.available(), reason="requires native physical parsers")
def test_def_and_spef_feed_native_setup_sta(tmp_path):
    fl = tmp_path / "input.def"
    fl.write_text("""VERSION 5.8 ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 10000 10000 ) ;
COMPONENTS 1 ;
- U1 INV + FIXED ( 9000 1000 ) N ;
END COMPONENTS
PINS 1 ;
- a + NET a + DIRECTION INPUT
 + FIXED ( 1000 1000 ) N ;
END PINS
END DESIGN
""")
    spef = tmp_path / "test.spef"
    spef.write_text("""*SPEF "IEEE 1481-1998"
*C_UNIT 1 FF
*R_UNIT 1 KOHM
*NAME_MAP
*1 a
*D_NET *1 50
*CONN
*P a I
*I U1:A I
*CAP
1 U1:A 40
2 branch 10
*RES
1 a U1:A 2
2 a branch 1
*END
""")
    lib = library()
    nl = Netlist("top", ["a"], ["y"])
    nl.add_cell("INV", {"A": "a", "Y": "y"})
    est, info = estimate_wires(nl, lib, read_def(fl))
    assert info["hpwl_um"] == 8 and "a" in est
    assert info["peak_tile_wire_demand_um_per_um2"] > info["wire_demand_um_per_um2"]
    parasitics = read_spef(spef)
    assert parasitics["a"] == pytest.approx((0.05, 0.08))
    c = Constraints(period=2)
    assert analyze_native(nl, lib, c, parasitics=parasitics).wns == pytest.approx(analyze(nl, lib, c, parasitics).wns)
    assert analyze_native(nl, lib, c, parasitics=parasitics).wns < analyze_native(nl, lib, c).wns


@pytest.mark.skipif(not native.available(), reason="requires native retiming solver")
def test_retime_shortens_a_stage_and_preserves_protected_boundaries():
    lib = library()
    nl = Netlist("pipe", ["clk", "a"], ["y"], clock="clk")
    nl.add_cell("DFF", {"CLK": "clk", "D": "a", "Q": "q"})
    for a, b in zip(("q", "a1", "a2", "a3"), ("a1", "a2", "a3", "y")):
        nl.add_cell("BUF", {"A": a, "Y": b})
    _, stats = retime(nl, lib, Constraints(period=5, clock_port="clk"))
    assert stats["moves"] > 0 and stats["period_after_ns"] < stats["period_before_ns"]
    for gate in nl.cells[1:]:
        gate.attributes = ("NO_RETIME",)
    assert retime(nl, lib, Constraints(period=5))[1]["moves"] == 0


@pytest.mark.skipif(not native.available(), reason="requires native retiming solver")
def test_retime_uses_bounded_windows_and_preserves_outside_cells():
    lib = library()
    nl = Netlist("pipe", ["clk", "a", "independent"], ["y"], clock="clk")
    nl.add_cell("DFF", {"CLK": "clk", "D": "a", "Q": "q"})
    for a, b in zip(("q", "a1", "a2", "a3"), ("a1", "a2", "a3", "y")):
        nl.add_cell("BUF", {"A": a, "Y": b})
    decoys = [nl.add_cell("BUF", {"A": "independent", "Y": f"noise{i}"}) for i in range(130)]
    for c in decoys:
        c.attributes = ("NO_RETIME",)
    result, stats = retime(nl, lib, Constraints(period=5, clock_port="clk"))
    assert stats["moves"] > 0 and stats["window_cells"] == 5
    published = {c.name: c for c in result.cells}
    assert all(published[c.name] is c for c in decoys)


def test_scan_cli_writes_balanced_chain_and_openroad_bundle(tmp_path):
    rtl = tmp_path / "bank.v"
    rtl.write_text("module bank(input clk, input [4:0] d, output reg [4:0] q); always @(posedge clk) q <= d; endmodule\n")
    bundle = tmp_path / "bundle"
    assert main(["export", str(rtl), "--top", "bank", "--openroad", str(bundle), "--fast",
                 "--lib", str(ROOT / "libs/tiny_generic.lib"), "--insert-scan", "--scan-chains", "2"]) == 0
    import json
    scan = json.loads((bundle / "scan_chains.json").read_text())
    assert [len(c["cells"]) for c in scan["chains"]] == [3, 2]
    assert scan["scan_bits"] == 5
    assert "set_case_analysis 0" in (bundle / "constraints.sdc").read_text()
    assert "SCANCHAINS 2" in (bundle / "scan_chains.def").read_text()
    assert "input [1:0] scan_in" in (bundle / "synth_netlist.v").read_text()


def test_scan_uses_real_sky130_scan_flip_flop_and_test_icg():
    lib = load_liberty(ROOT / "libs/sky130_fd_sc_hd__tt_025C_1v80.lib")
    nl = Netlist("gated", ["a", "clk", "en"], ["y"], clock="clk")
    prefix = "sky130_fd_sc_hd__"
    nl.add_cell(prefix + "dlclkp_1", {"CLK": "clk", "GATE": "en", "GCLK": "gclk"}).attributes = ("DONT_TOUCH", "NO_RETIME")
    nl.add_cell(prefix + "dfxtp_1", {"CLK": "gclk", "D": "a", "Q": "y"})
    modified, _, scan = insert(nl, lib, 1)
    assert scan["scan_bits"] == 1 and not scan["unscanned"]
    assert any(c.type.startswith(prefix + "sdlclkp") and "scan_enable" in c.pins.values() for c in modified.cells)
    assert any(c.type.startswith(prefix + "sdfxtp") and c.pins["CLK"] == "gclk" for c in modified.cells)
