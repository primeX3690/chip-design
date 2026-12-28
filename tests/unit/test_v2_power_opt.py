from dataclasses import replace
from pathlib import Path

import pytest

from evohdl.eda import native
from evohdl.eda.cec import sequential_equiv_matched
from evohdl.eda.lec import bus_verilog
from evohdl.eda.liberty import Pin, Table, TimingArc, load_liberty, parse_liberty
from evohdl.eda.netlist import Netlist
from evohdl.eda.power_opt import PowerOptions, _bank_layout, apply, cycle_view
from evohdl.eda.sta import Constraints, estimate_power


ROOT = Path(__file__).resolve().parents[2]


def enabled_bank(lib, width=4):
    nl = Netlist("bank", ["clk", "en"] + [f"d{i}" for i in range(width)],
                 [f"q{i}" for i in range(width)], clock="clk")
    for i in range(width):
        nl.add_cell("MUX2", {"S": "en", "A": f"q{i}", "B": f"d{i}", "Y": f"next{i}"})
        nl.add_cell("DFF", {"CLK": "clk", "D": f"next{i}", "Q": f"q{i}"})
    return nl


def test_clock_gating_uses_low_latch_and_proves_next_state():
    lib = load_liberty(ROOT / "libs/tiny_generic.lib")
    for width, expected in ((3, 0), (4, 1)):
        original = enabled_bank(lib, width)
        cons = Constraints(period=5)
        nl, output_lib, _, state_model, stats = apply(original, lib, cons, PowerOptions(clock_gating=True))
        assert stats["clock_gates"] == expected
        assert sequential_equiv_matched(original.to_aig(lib), state_model.to_aig(output_lib)).status == "EQUIVALENT"
        assert len(original.cells) == 2*width
        if expected:
            verilog = bus_verilog(nl, output_lib)
            assert "always @* if (!CLK)" in verilog and "DONT_TOUCH = 1, NO_RETIME = 1" in verilog
            assert "MUX2" not in verilog
            assert estimate_power(state_model, output_lib, cons, physical=nl)["total_uW"] > 0


def test_clock_gating_prefers_library_icg_with_internal_state_pin():
    from evohdl.eda.liberty import LibCell

    lib = load_liberty(ROOT / "libs/tiny_generic.lib")
    pins = {p: Pin(p, d) for p, d in (("CP", "input"), ("EN", "input"), ("Z", "output"), ("M0", "internal"))}
    lib.cells["ICG"] = LibCell("ICG", 3, pins=pins, clock_gate=("CP", "EN", "Z"))
    nl, _, _, _, stats = apply(enabled_bank(lib), lib, Constraints(), PowerOptions(clock_gating=True))
    assert stats["clock_gates"] == 1 and stats["uncharacterized_clock_gates"] == 0
    assert not nl.macro_verilog and nl.cells[-1].type == "ICG"
    delay = Table([0.01], [0.02], [[0.02]])
    pins["Z"].arcs.append(TimingArc("CP", "positive_unate", "combinational", {"cell_rise": delay, "cell_fall": delay}))
    _, _, _, _, stats = apply(enabled_bank(lib, 8), lib, Constraints(), PowerOptions(clock_gating=True))
    assert stats["clock_gates"] == 2 and stats["gated_bits"] == 8


def test_mbff_bus_metadata_from_liberty():
    lib = parse_liberty('''library(test) {
      type (bits) { base_type : array; data_type : bit; bit_width : 2; bit_from : 1; bit_to : 0; }
      cell (DFF2) {
        ff_bank (IQ, IQN, 2) { clocked_on : "CP"; next_state : "DATA"; }
        pin (CP) { direction : input; }
        bus (DATA) { bus_type : bits; direction : input; }
        bus (OUT) { bus_type : bits; direction : output; function : "IQ"; }
      }
    }''')
    assert _bank_layout(lib.cells["DFF2"]) == ("CP", [("DATA[0]", "OUT[0]"), ("DATA[1]", "OUT[1]")])


def test_clock_gating_recognizes_decomposed_feedback_even_without_a_library_mux():
    lib = load_liberty(ROOT / "libs/tiny_generic.lib").without(["MUX2"])
    nl = enabled_bank(lib)
    nl.cells = [c for c in nl.cells if c.type == "DFF"]
    nl.add_cell("INV", {"A": "en", "Y": "nen"}).name = "invert_en"
    for i in range(4):
        nl.add_cell("NAND2", {"A": "en", "B": f"d{i}", "Y": f"a{i}"}).name = f"gate_a{i}"
        nl.add_cell("NAND2", {"A": "nen", "B": f"q{i}", "Y": f"b{i}"}).name = f"gate_b{i}"
        nl.add_cell("NAND2", {"A": f"a{i}", "B": f"b{i}", "Y": f"next{i}"}).name = f"merge{i}"
    _, out_lib, _, model, stats = apply(nl, lib, Constraints(), PowerOptions(clock_gating=True))
    assert stats["gated_bits"] == 4
    assert sequential_equiv_matched(nl.to_aig(lib), model.to_aig(out_lib)).status == "EQUIVALENT"


def test_clock_gating_recognizes_liberty_enable_flop():
    lib = load_liberty(ROOT / "libs/tiny_generic.lib")
    plain = lib.cells["DFF"]
    model = "(D&DE)|(IQ&!DE)"
    state = (("IQ", "IQN"), {"clocked_on": "CLK", "next_state": model})
    lib.cells["EDFF"] = replace(plain, name="EDFF", ff_next_state=model, sequential=(state,),
                                pins={**plain.pins, "DE": Pin("DE", "input")})
    nl = enabled_bank(lib)
    nl.cells = [c for c in nl.cells if c.type == "DFF"]
    for i, c in enumerate(nl.cells):
        c.type = "EDFF"
        c.pins.update(DE="en", D=f"d{i}")
    old = cycle_view(nl, lib)
    candidate, out_lib, _, reduced, stats = apply(nl, lib, Constraints(), PowerOptions(clock_gating=True))
    assert stats["clock_gates"] == 1 and stats["gated_bits"] == 4
    assert not any(c.type == "EDFF" for c in candidate.cells)
    assert sequential_equiv_matched(old.to_aig(lib), reduced.to_aig(out_lib)).status == "EQUIVALENT"


def test_synth_cli_power_preset_is_opt_in(tmp_path, capsys):
    from evohdl.eda.cli import main
    import json

    rtl = tmp_path / "bank.v"
    rtl.write_text("module bank(input clk, en, input [3:0] d, output reg [3:0] q); "
                   "always @(posedge clk) if (en) q <= d; endmodule\n")
    output = tmp_path / "gates.v"
    args = ["synth", str(rtl), "--top", "bank", "--out", str(output), "--fast"]
    assert main(args) == 0
    assert "DONT_TOUCH" not in output.read_text()
    assert "power_optimization" not in json.loads(capsys.readouterr().out)
    assert main([*args, "--v2-power-opt"]) == 0
    assert "DONT_TOUCH" in output.read_text()
    report = json.loads(capsys.readouterr().out)
    assert report["power_optimization"]["gated_bits"] == 4
    assert report["power_optimization"]["lec"] == "EQUIVALENT"


@pytest.mark.skipif(not native.available(), reason="MBFF hold checks require native STA")
def test_benchmark_mbff_guardrails_and_equivalence():
    lib = load_liberty(ROOT / "libs/tiny_generic.lib")
    nl = enabled_bank(lib)
    options = PowerOptions(mbff=True, benchmark_macros=True)
    assert apply(nl, lib, Constraints(period=5), options)[-1]["mbff_cells"] == 0
    hold_table = Table([0.0], [0.0], [[-0.08]])
    lib.cells["DFF"].pins["D"].arcs.append(TimingArc("CLK", "non_unate", "hold_rising",
                                                    {"rise_constraint": hold_table, "fall_constraint": hold_table}))
    phys, output_lib, _, model, stats = apply(nl, lib, Constraints(period=5), options)
    assert stats["mbff_cells"] == 1 and stats["merged_bits"] == 4
    assert phys.area(output_lib) == nl.area(lib)
    assert sequential_equiv_matched(nl.to_aig(lib), model.to_aig(output_lib)).status == "EQUIVALENT"
    assert apply(nl, lib, Constraints(period=0.01), options)[-1]["mbff_cells"] == 0


@pytest.mark.skipif(not native.available(), reason="MBFF hold checks require native STA")
def test_mbff_preserves_shared_reset_polarity_and_excludes_incompatible_nets():
    lib = load_liberty(ROOT / "libs/tiny_generic.lib")
    cell = lib.cells["DFF"]
    hold = Table([0.0], [0.0], [[-0.08]])
    tables = {"rise_constraint": hold, "fall_constraint": hold}
    cell.pins["D"].arcs.append(TimingArc("CLK", "non_unate", "hold_rising", tables))
    clear = replace(cell.pins["Q"].arcs[0], related_pin="RST_B", timing_type="clear")
    pins = dict(cell.pins, Q=replace(cell.pins["Q"], arcs=[*cell.pins["Q"].arcs, clear]),
                RST_B=Pin("RST_B", "input", 0.002, arcs=[TimingArc("CLK", "non_unate", t, tables)
                                                         for t in ("recovery_rising", "removal_rising")]))
    lib.cells["RDFF"] = replace(cell, name="RDFF", pins=pins,
                                sequential=((('IQ', 'IQN'), {"clocked_on": "CLK", "next_state": "D", "clear": "!RST_B"}),))
    nl = enabled_bank(lib)
    nl.inputs.extend(("rst_a_n", "rst_b_n"))
    for i, ff in enumerate(c for c in nl.cells if c.type == "DFF"):
        ff.type = "RDFF"
        ff.pins["RST_B"] = "rst_a_n" if i < 3 else "rst_b_n"
    options = PowerOptions(mbff=True, benchmark_macros=True)
    original = nl.to_aig(lib)
    physical, out_lib, _, functional, stats = apply(nl, lib, Constraints(period=5), options)
    assert stats["merged_bits"] == 2
    assert [c.pins["RST_B"] for c in physical.cells if c.type.startswith("EVOHDL_MBFF")] == ["rst_a_n"]
    assert ".RST_B(RST_B)" in bus_verilog(physical, out_lib)
    assert sequential_equiv_matched(original, functional.to_aig(out_lib)).status == "EQUIVALENT"


@pytest.mark.skipif(not native.available(), reason="multi-Vt requires native STA")
def test_multi_vt_slack_guard_and_protected_instance():
    lib = load_liberty(ROOT / "libs/tiny_generic.lib")
    lib.cells["INV"].vt_group = "LVT"
    lib.cells["INV_HVT"] = replace(lib.cells["INV"], name="INV_HVT", vt_group="HVT", leakage=0.01)
    nl = Netlist("inverters", ["a", "b"], ["y", "z"])
    nl.add_cell("INV", {"A": "a", "Y": "y"})
    nl.add_cell("INV", {"A": "b", "Y": "z"}).attributes = ("NO_RETIME",)
    options = PowerOptions(multi_vt=True)
    phys, _, _, _, stats = apply(nl, lib, Constraints(period=5), options)
    assert stats["vt_swaps"] == 1
    assert [c.type for c in phys.cells] == ["INV_HVT", "INV"]
    lib.wire_loads["small"] = {"cap": 0.002, "slope": 1.0, "fanout_length": {1: 1.0}}
    wire_cons = Constraints(period=5, wire_model="liberty", wire_load_name="small")
    assert apply(nl, lib, wire_cons, options)[-1]["vt_swaps"] == 1
    assert apply(nl, lib, Constraints(period=0.01), options)[-1]["vt_swaps"] == 0
    pin = lib.cells["INV_HVT"].pins["Y"]
    slower = {name: replace(table, values=[[8*v for v in row] for row in table.values])
              for name, table in pin.arcs[0].tables.items()}
    lib.cells["INV_HVT"].pins = dict(lib.cells["INV_HVT"].pins, Y=replace(pin, arcs=[replace(pin.arcs[0], tables=slower)]))
    assert apply(nl, lib, Constraints(period=0.22), options)[-1]["vt_swaps"] == 0
