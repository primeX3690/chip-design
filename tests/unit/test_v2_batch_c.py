"""Check mapped connectivity and inject single-bit state faults."""
from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from evohdl.eda import native
from evohdl.eda.defense import DefenseOptions, apply
from evohdl.eda.dft_scan import insert
from evohdl.eda.flow import run_flow_rtl
from evohdl.eda.lec import bus_verilog
from evohdl.eda.liberty import LibCell, Pin, Table, TimingArc, load_liberty
from evohdl.eda.netlist import Netlist

pytestmark = pytest.mark.skipif(not native.available(), reason="needs Batch C native kernel")


@pytest.fixture
def lib():
    return load_liberty(Path(__file__).resolve().parents[2] / "libs/tiny_generic.lib")


def storage(bits=1):
    nl = Netlist("control", inputs=["clk", *(f"d{i}" for i in range(bits))], clock="clk")
    for i in range(bits):
        q = f"state[{i}]"
        nl.outputs.append(q)
        nl.add_cell("DFF", {"CLK": "clk", "D": f"d{i}", "Q": q})
    return nl


def test_tmr_all_single_lane_faults(lib):
    nl, report = apply(storage(), lib, DefenseOptions(tmr=True))
    assert report["lec"] == "EQUIVALENT" and report["tmr_registers"] == 1
    assert report["tmr_output_survival_pct"] == report["tmr_fault_detected_pct"] == 100
    q = [c.pins["Q"] for c in nl.cells if c.type == "DFF"]
    for expected in (0, 1):
        for bit in q:
            state = {p: expected ^ (p == bit) for p in q}
            outs, nxt, _ = nl.simulate(lib, {"d0": expected}, state)
            assert outs == {"state[0]": expected, "tmr_scrub_err": 1}
            assert set(nxt.values()) == {expected}
    assert all({"DONT_TOUCH", "NO_RETIME"} <= set(c.attributes) for c in nl.cells)


def test_safe_fsm_recovers_each_single_bit_upset(lib):
    nl, report = apply(storage(3), lib, DefenseOptions(safe_fsm=True))
    assert report["lec"] == "EQUIVALENT"
    q = [c.pins["Q"] for c in nl.cells if c.type == "DFF"]
    assert len(q) == 6
    words = []
    for i in range(8):
        ins = {f"d{bit}": (i >> bit) & 1 for bit in range(3)}
        _, state, _ = nl.simulate(lib, ins)
        words.append(state)
        for bit in q:
            outs, recovered, _ = nl.simulate(lib, ins, {**state, bit: state[bit] ^ 1})
            assert outs["fsm_illegal_state"] == 1
            assert not any(recovered.values())
    assert min(sum(a[k] != b[k] for k in q) for i, a in enumerate(words) for b in words[:i]) == 3


def test_lockstep_flags_shadow_register_fault(lib):
    nl, report = apply(storage(), lib, DefenseOptions(lockstep=True))
    assert report["lockstep_registers"] == 1
    shadow = next(c.pins["Q"] for c in nl.cells if c.type == "DFF" and c.pins["Q"] != "state[0]")
    assert nl.simulate(lib, {"d0": 0}, {shadow: 1})[0]["lockstep_fault"] == 1
    assert nl.simulate(lib, {"d0": 0})[0]["lockstep_fault"] == 0


def test_logic_lock_correct_key_and_corruption(lib):
    nl = Netlist("gates", inputs=["a", "b", "c", "clk"], outputs=["q"], clock="clk")
    nl.add_cell("XOR2", {"A": "a", "B": "b", "Y": "raw"})
    nl.add_cell("XOR2", {"A": "raw", "B": "c", "Y": "q"})
    nl.add_cell("AND2", {"A": "a", "B": "b", "Y": "state_data"})
    for i in range(8):
        nl.add_cell("DFF", {"CLK": "clk", "D": "state_data", "Q": f"s{i}"})
    locked, report = apply(nl, lib, DefenseOptions(key_bits=1, secret=1))
    assert report["lec"] == "EQUIVALENT"
    assert report["wrong_key_output_bit_pct"] == 100
    assert "input [0:0] key_in;" in bus_verilog(locked, lib)


def test_logic_lock_covers_registered_and_constant_output_bits(lib):
    nl = storage()
    nl.inputs.append("b")
    nl.outputs.append("constant_bit")
    nl.aliases["constant_bit"] = "1'b0"
    nl.add_cell("XOR2", {"A": "d0", "B": "b", "Y": "state_d"})
    nl.cells[0].pins["D"] = "state_d"
    _, report = apply(nl, lib, DefenseOptions(key_bits=1))
    assert report["lec"] == "EQUIVALENT"
    assert report["lock_output_bits"] == 2 and report["lock_reachable_output_bits"] == 2
    assert report["wrong_key_output_bit_pct"] == report["wrong_key_output_bit_structural_upper_pct"] == 100
    assert report["wrong_key_d_pin_bit_pct"] == 100


def test_logic_lock_preserves_internal_fanout_of_aliased_output(lib):
    nl = Netlist("fanout", inputs=["a", "b", "clk"], outputs=["data", "copy", "q"], clock="clk",
                 aliases={"data": "data", "copy": "data"})
    nl.add_cell("XOR2", {"A": "a", "B": "b", "Y": "data"})
    nl.add_cell("DFF", {"CLK": "clk", "D": "copy", "Q": "q"})
    locked, report = apply(nl, lib, DefenseOptions(key_bits=3, secret=5))
    assert report["lec"] == "EQUIVALENT"
    assert report["lock_reachable_output_bits"] == report["lock_output_bits"] == 3
    assert report["wrong_key_output_bit_pct"] > 45
    # For key 4, only bit 0 is wrong. The exported data is flipped, but
    # the register sees one flip at its D lock, independent of its output alias.
    pins = {"a": 1, "key_in[0]": 0, "key_in[1]": 0, "key_in[2]": 1}
    outputs, state, _ = locked.simulate(lib, pins)
    assert outputs == {"data": 0, "copy": 1, "q": 0}
    assert list(state.values()) == [0]
    for c in locked.cells[len(nl.cells):]:
        assert {"DONT_TOUCH", "NO_RETIME"} <= set(c.attributes)


def test_scan_with_tmr_uses_voted_scan_output(lib):
    nl, lib, scan = insert(storage(), lib, 1)
    hardened, report = apply(nl, lib, DefenseOptions(tmr=True), scan=scan)
    assert report["lec"] == "EQUIVALENT"
    assert hardened.resolve(scan["chains"][0]["scan_out"]) == "state[0]"
    assert sum(c.type.startswith("EVOHDL_SCAN_") for c in hardened.cells) == 3


def test_safe_state_and_scan_use_distinct_storage(lib):
    source = """module ctl(input clk, next_state, data, output reg state, value);
    always @(posedge clk) begin state <= next_state; value <= data; end
    endmodule"""
    result = run_flow_rtl(source, "ctl", lib, effort=1, fast=True, remap_iters=0, scan_chains=1,
                          defense_options=DefenseOptions(safe_fsm=True, tmr=True))
    assert result["defense"]["fsm_prescan_lec"] == result["defense"]["lec"] == "EQUIVALENT"
    assert result["scan"]["scan_bits"] == result["defense"]["tmr_registers"] == 1


def test_dual_rail_precharge_and_evaluate(lib):
    base = Netlist("control", inputs=["a", "b"], outputs=["q"])
    base.add_cell("XOR2", {"A": "a", "B": "b", "Y": "q"})
    nl, report = apply(base, lib, DefenseOptions(sca=True, sca_modules=("control",)))
    assert report["sca"]["settled_rail_protocol"] == report["lec"] == "EQUIVALENT"
    for a, b in ((0, 0), (0, 1), (1, 0), (1, 1)):
        assert nl.simulate(lib, {"a": a, "b": b})[0] == {"q": 0, "sca_neg_0": 0}
        assert nl.simulate(lib, {"a": a, "b": b, "sca_eval": 1})[0] == {"q": a ^ b, "sca_neg_0": 1 ^ a ^ b}


def _set_fixture(lib):
    buf = lib.cells["BUF"]
    shape = Table([0.001, 2], [0.0, 0.5], [[0.2, 0.2], [0.2, 0.2]])
    timing = {"cell_rise": shape, "cell_fall": shape}
    delay = replace(buf, name="SET_DELAY", pins={**buf.pins, "Y": replace(buf.pins["Y"],
                    arcs=[TimingArc("A", "positive_unate", tables=timing)])})
    guard = LibCell("SET_GUARD", 2, pins={"A": Pin("A", "input"), "B": Pin("B", "input"),
                    "Y": Pin("Y", "output", function="IQ", arcs=[TimingArc(p, "positive_unate", tables=timing) for p in ("A", "B")])},
                    latch=(("IQ", "IQN"), {"data_in": "A", "enable": "!(A^B)"}))
    lib.cells.update(SET_DELAY=delay, SET_GUARD=guard)
    return DefenseOptions(set_delay_cell=delay.name, set_guard_cell=guard.name)


def test_set_guard_rejects_insufficient_characterized_delay(lib):
    options = _set_fixture(lib)
    with pytest.raises(ValueError, match="at least 100 ps"):
        apply(storage(), lib, replace(options, set_raw_delay_ps=125))
    out, report = apply(storage(), lib, options)
    assert report["lec"] == "EQUIVALENT"
    assert report["set_filter"]["minimum_grid_aperture_ps"] == 200
    assert len([c for c in out.cells if "DONT_TOUCH" in c.attributes]) == 2


def test_set_guard_checks_nominal_slew_load_and_native_sta(lib):
    options = _set_fixture(lib)
    result = run_flow_rtl("module dut(input a,b,output y); assign y=a^b; endmodule", "dut", lib,
                          effort=1, fast=True, remap_iters=0, defense_options=options)
    report = result["defense"]["set_filter"]
    assert report["nominal_slew_and_load"] == "IN_GRID"
    assert report["steady_native_period_ns"] >= 0.2


def test_all_defense_passes_in_native_region_hierarchy(lib, tmp_path):
    from evohdl.eda.defense_hier import synthesize
    from evohdl.eda.native_hier import verify_store

    (tmp_path / "control.v").write_text("""module ctl(input clk,a,b,c, output reg state,q, output y);
    always @(posedge clk) begin state<=a; q<=b; end
    assign y=c;
    endmodule""")
    (tmp_path / "comb.v").write_text("""module comb(input a,b,c, output [2:0] y);
    assign y={a^b^c,a,b};
    endmodule""")
    manifest = tmp_path / "chain.json"
    manifest.write_text(json.dumps({"top": "chip", "modules": {
        "controller": {"rtl": "control.v", "top": "ctl", "passes": ["tmr", "fsm"]},
        "locked": {"rtl": "comb.v", "top": "comb", "passes": ["lock"]},
        "shielded": {"rtl": "comb.v", "top": "comb", "passes": ["sca", "set"]},
    }, "placements": ["controller", "locked", "shielded", "controller"]}))
    options = replace(_set_fixture(lib), tmr=True, safe_fsm=True, key_bits=1, sca=True, sca_modules=("shielded",))
    gates, store = tmp_path / "chip.v", tmp_path / "chip.evt"
    result = synthesize(manifest, lib, options, gates, store, region_tiles=2)
    assert result["lec"] == "EQUIVALENT" and result["regions"]["instances"] == 2
    assert result["regions"]["region_local_verdict"] == result["regions"]["miter_verdict"] == 1
    assert all(b["ilm"]["protected_comb_cells"] > 0 for b in result["blocks"].values())
    assert result["blocks"]["shielded"]["defense"]["set_filter"]["nominal_slew_and_load"] == "IN_GRID"
    assert verify_store(store) > 3
    text = gates.read_text()
    assert "DONT_TOUCH = 1, NO_RETIME = 1" in text and ".sca_eval(sca_eval)" in text and ".key_in_0_(key_in[0])" in text


def test_set_guard_rejects_short_pulse_in_timed_cell_model(lib, tmp_path):
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("timed SET probe needs Icarus Verilog")
    options = _set_fixture(lib)
    base = Netlist("probe", inputs=["drive"], outputs=["sense"], aliases={"sense": "drive"})
    nl, _ = apply(base, lib, options)
    source = tmp_path / "pulse.v"
    source.write_text("""`timescale 1ps/1ps
module SET_DELAY(input A, output reg Y);
  always @(A) Y <= #200 A;
endmodule
module SET_GUARD(input A, B, output reg Y);
  always @(A or B) if (A === B) Y <= A;
endmodule
""" + bus_verilog(nl, lib) + """
module test;
  reg drive;
  wire sense;
  probe dut(drive, sense);
  initial begin
    #1; drive = 0;
    #399; if (sense !== 0) $fatal(1, "initial settle");
    drive = 1; #99; drive = 0;
    #350; if (sense !== 0) $fatal(1, "SET passed");
    drive = 1; #201; if (sense !== 1) $fatal(1, "valid edge lost");
    drive = 0; #99; drive = 1;
    #350; if (sense !== 1) $fatal(1, "falling SET passed");
    $finish;
  end
  always @(sense) if (($time > 400 && $time < 849 && sense !== 0) ||
                     ($time > 1050 && sense !== 1)) $fatal(1, "output glitch");
endmodule
""")
    out = tmp_path / "pulse"
    subprocess.run(["iverilog", "-g2012", "-s", "test", "-o", str(out), str(source)], check=True)
    subprocess.run(["vvp", str(out)], check=True)
