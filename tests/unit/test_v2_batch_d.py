import json
from pathlib import Path

import pytest

from evohdl.eda import native
from evohdl.eda.cli import main
from evohdl.eda.cryo import CryoOptions, balance_pulses, prepare_library, pulse_cone, timing_report
from evohdl.eda.flow import run_flow_rtl
from evohdl.eda.liberty import Table, load_liberty, parse_liberty
from evohdl.eda.netlist import Netlist
from evohdl.eda.sta import Constraints


pytestmark = pytest.mark.skipif(not native.available(), reason="Cryo-CMOS needs the C++17 kernel")
LIB = Path(__file__).resolve().parents[2] / "libs/tiny_generic.lib"


def test_characterized_pvt_preserves_nldm_and_filters_high_stack():
    text = LIB.read_text().replace("nom_voltage : 1.0;", """
      nom_voltage : 0.5;
      default_operating_conditions : cold;
      operating_conditions (cold) { temperature : 4.2; voltage : 0.48; }
      cryo_wire_resistance_scale : 0.4;
      cell (NAND4) {
        area : 3;
        pin (A) { direction : input; } pin (B) { direction : input; }
        pin (C) { direction : input; } pin (D) { direction : input; }
        pin (Y) { direction : output; function : "!(A&B&C&D)"; }
      }
    """)
    source = parse_liberty(text)
    lib, wire, report = prepare_library(source, CryoOptions())
    assert lib.cells["INV"] is source.cells["INV"]
    assert "NAND4" in source.cells and "NAND4" not in lib.cells
    assert lib.voltage == 0.48 and wire == (1.0, 0.4)
    assert report["model"] == "characterized Liberty"
    with pytest.raises(ValueError, match="Load the matching corner"):
        prepare_library(source, CryoOptions("77K"))
    cold_77 = parse_liberty(text.replace("temperature : 4.2", "temperature : -196.15"))
    assert prepare_library(cold_77, CryoOptions("77K"))[2]["model"] == "characterized Liberty"


def test_analytic_fallback_is_isolated_from_room_temperature_library():
    original = load_liberty(LIB)
    deep, wire, summary = prepare_library(original, CryoOptions(voltage=0.15))
    cold, other_wire, _ = prepare_library(original, CryoOptions("77K"))
    assert original.voltage == 1.0 and deep.voltage == 0.15 and cold.voltage == 0.55
    original_arc = original.cells["INV"].pins["Y"].arcs[0]
    deep_arc = deep.cells["INV"].pins["Y"].arcs[0]
    assert deep_arc.tables["cell_rise"].values[0][0] > original_arc.tables["cell_rise"].values[0][0]
    assert wire[1] < other_wire[1] < 1 and summary["model_reference_vth_shift_V"] > 0


def test_buffer_repair_preserves_logic_and_counts_extracted_delay():
    lib = load_liberty(LIB)
    for kind, delay in (("BUF", 0.020), ("AND2", 0.037)):
        for arc in lib.cells[kind].pins["Y"].arcs:
            for edge in ("cell_rise", "cell_fall"):
                arc.tables[edge] = Table([0], [0], [[delay]])
    nl = Netlist("pulses", ["start", "en"], ["pulse_fast", "pulse_slow"], aliases={"pulse_fast": "start", "pulse_slow": "slow"})
    nl.add_cell("AND2", {"A": "start", "B": "en", "Y": "slow"})
    gold = nl.to_aig(lib)
    from evohdl.eda.cec import combinational_equiv

    cons, wire, options = Constraints(), (1.0, 0.5), CryoOptions()
    assert timing_report(nl, lib, cons, wire, options, nl.outputs)["pulse_skew_ps"] == pytest.approx(37)
    pulse_cone(nl, lib, nl.outputs, protect=True)
    assert balance_pulses(nl, lib, cons, wire, nl.outputs, options.jitter_ps) == 1
    assert all("NO_RETIME" in c.attributes for c in nl.cells)
    assert timing_report(nl, lib, cons, wire, options, nl.outputs)["pulse_skew_ps"] == pytest.approx(17)
    annotated = timing_report(nl, lib, cons, wire, options, nl.outputs, {"slow": (0.01, 0.02)})
    assert annotated["pulse_skew_ps"] == pytest.approx(27)
    assert annotated["pulse_status"] == "VIOLATED"
    assert combinational_equiv(gold, nl.to_aig(lib)).status == "EQUIVALENT"


def test_cli_cryo_is_opt_in_and_emits_pulse_constraints(tmp_path, capsys):
    rtl = tmp_path / "decode.v"
    rtl.write_text("module decode(input a, b, c, output pulse_a, pulse_b); "
                   "assign pulse_a = a & b; assign pulse_b = a & c; endmodule\n")
    out = tmp_path / "decode_gates.v"
    args = ["synth", str(rtl), "--top", "decode", "--out", str(out), "--fast", "--retime"]
    assert main(args) == 0
    assert "cryo" not in json.loads(capsys.readouterr().out)
    assert main([*args, "--cryo-temp", "77K", "--cryo-power-first"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["verified_internal"] == "EQUIVALENT"
    assert report["cryo"]["pulse_status"] == "MET" and report["cryo"]["temperature_K"] == 77
    assert report["cryo"]["sizing"]["target_met"] is True
    assert "NO_RETIME" in out.read_text()
    assert "set_min_delay" in out.with_suffix(".cryo.sdc").read_text()
    assert "+ SHIELDNET VSS" in out.with_suffix(".cryo.def").read_text()
    assert main(["sta", str(out), "--top", "decode", "--mapped", "--cryo-temp", "77K"]) == 0
    routed_view = json.loads(capsys.readouterr().out)
    assert routed_view["pulse_skew_ps"] == pytest.approx(report["cryo"]["pulse_skew_ps"])
    with pytest.raises(SystemExit, match="require --cryo"):
        main([*args, "--pulse-jitter-max", "20"])


def test_cryo_can_gate_one_register_with_a_characterized_latch_icg():
    text = LIB.read_text().rstrip().removesuffix("}") + '''
      cell (ICG_TEST) {
        area : 2;
        clock_gating_integrated_cell : latch_posedge;
        latch (IQ, IQN) { enable : "!CLK"; data_in : "EN"; }
        pin (CLK) { direction : input; clock_gate_clock_pin : true; capacitance : 0.002; }
        pin (EN) { direction : input; clock_gate_enable_pin : true; capacitance : 0.002; }
        pin (GCLK) {
          direction : output; clock_gate_out_pin : true; function : "CLK&IQ";
          timing () {
            related_pin : "CLK"; timing_sense : positive_unate;
            cell_rise () { index_1 ("0.020"); index_2 ("0.030"); values ("0.040"); }
            cell_fall () { index_1 ("0.020"); index_2 ("0.030"); values ("0.040"); }
          }
        }
      }
    }'''
    rtl = "module reg_en(input clk, en, d, output reg q); always @(posedge clk) if (en) q <= d; endmodule"
    guarded = run_flow_rtl(rtl, "reg_en", parse_liberty(text), effort=1, fast=True, cryo_options=CryoOptions())
    assert guarded["power_optimization"]["gated_bits"] == 1
    assert guarded["power_optimization"]["uncharacterized_clock_gates"] == 0
    assert guarded["verified"] == "EQUIVALENT"
    assert any(c.type == "ICG_TEST" for c in guarded["netlist"].cells)
    fallback = run_flow_rtl(rtl, "reg_en", load_liberty(LIB), effort=1, fast=True, cryo_options=CryoOptions())
    assert fallback["power_optimization"]["clock_gates"] == 0
