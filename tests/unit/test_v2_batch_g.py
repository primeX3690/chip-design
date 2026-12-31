import pytest

from evohdl.eda import native
from evohdl.eda.aig import Aig
from evohdl.eda.area_recovery import pack_scan, recover
from evohdl.eda.cec import combinational_equiv
from evohdl.eda.flow import run_flow
from evohdl.eda.liberty import LibCell, Library, Pin, Table, TimingArc, _FuncParser, parse_liberty
from evohdl.eda.netlist import NCell, Netlist
from evohdl.eda.sta import Constraints


def _table(value):
    return Table([0.05], [0.01], [[value]])


def _delay(pin, delay, slew=0.05, *, clock=False):
    return TimingArc(pin, "positive_unate", "rising_edge" if clock else "combinational", {
        "cell_rise": _table(delay), "cell_fall": _table(delay),
        "rise_transition": _table(slew), "fall_transition": _table(slew)})


def _gate(name, formula, inputs, area, delay, cap=0.001, slew=0.05):
    pins = {p: Pin(p, "input", cap) for p in inputs}
    pins["Y"] = Pin("Y", "output", function=formula, expr=_FuncParser(formula).parse(),
                    arcs=[_delay(p, delay, slew) for p in inputs], max_capacitance=0.05)
    return LibCell(name, area, area, pins)


def _ff(name, lanes, scan=False):
    pins = {"CLK": Pin("CLK", "input", 0.001)}
    states = []
    for i in range(lanes):
        suffix = str(i) if lanes > 1 else ""
        d, q, si, state = (p + suffix for p in ("D", "Q", "SI", "IQ"))
        expression = d if not scan else f"(SE & {si}) | (!SE & {d})"
        states.append(((state,), {"next_state": expression, "clocked_on": "CLK"}))
        for pin in (d, si) if scan else (d,):
            pins[pin] = Pin(pin, "input", 0.001, arcs=[
                TimingArc("CLK", timing_type=kind, tables={
                    "rise_constraint": _table(value), "fall_constraint": _table(value)})
                for kind, value in (("setup_rising", 0.03), ("hold_rising", -0.02))])
        pins[q] = Pin(q, "output", function=state, arcs=[_delay("CLK", 0.1, clock=True)])
    if scan:
        pins["SE"] = Pin("SE", "input", 0.001)
    return LibCell(name, lanes + 1, lanes + 1, pins, is_ff=True, ff_next_state=states[0][1]["next_state"],
                   ff_clocked_on="CLK", sequential=tuple(states))


@pytest.fixture
def library():
    if getattr(native.load(), "evo_area_logic", None) is None:
        pytest.skip("Batch G native kernel unavailable")
    cells = [_gate("big", "A & B", "AB", 4, 0.02, 0.004),
             _gate("small", "A & B", "AB", 1, 0.07),
             _gate("slow", "A & B", "AB", 0.5, 0.07, slew=0.8),
             _gate("or", "A | B", "AB", 2, 0.08),
             _gate("inv", "!A", "A", 1, 0.04),
             _gate("buf", "A", "A", 2, 0.7)]
    return Library("area_fixture", cells={c.name: c for c in cells}, default_max_transition=0.2)


def test_recovery_preserves_frozen_instance_and_proves_mapped_odc(library):
    nl = Netlist("recover", ["a", "b", "c"], ["result", "timing", "pure", "paired"], [
        NCell("upsized", "big", {"A": "b", "B": "c", "Y": "pure"}),
        NCell("start", "small", {"A": "a", "B": "b", "Y": "and"}),
        NCell("absorb", "or", {"A": "and", "B": "a", "Y": "result"}),
        NCell("first", "inv", {"A": "b", "Y": "neg"}),
        NCell("second", "inv", {"A": "neg", "Y": "paired"}),
        NCell("untouchable", "buf", {"A": "c", "Y": "timing"}, ("DONT_TOUCH", "NO_RETIME")),
    ])
    out, lib, _, _, stats = recover(nl, library, nl, nl, Constraints(period=2), conflict_limit=5000)
    assert stats["lec"] == "EQUIVALENT"
    assert stats["downsized"] == stats["buffer_collapses"] == stats["odc_rewrites"] == 1
    assert stats["area_after"] < stats["area_before"]
    assert stats["electrical_violations"] == 0
    assert out.cells[-1] is nl.cells[-1]
    assert {c.name: c.type for c in out.cells}["upsized"] == "small"
    assert combinational_equiv(nl.to_aig(lib), out.to_aig(lib)).status == "EQUIVALENT"


def test_independent_electrical_violation_keeps_its_driver_and_load(library):
    if getattr(native.load(), "evo_area_check_detailed", None) is None:
        pytest.skip("native kernel lacks per-net electrical checks")
    library.cells["bad_slew"] = _gate("bad_slew", "A", "A", 2, 0.7, slew=0.8)
    nl = Netlist("existing_slew", ["a", "b", "c"], ["y", "bad"], [
        NCell("candidate", "big", {"A": "a", "B": "b", "Y": "y"}),
        NCell("protected", "bad_slew", {"A": "c", "Y": "bad"}, ("DONT_TOUCH",)),
    ])
    out, _, _, _, stats = recover(nl, library, nl, nl, Constraints(period=2), conflict_limit=5000)
    assert out.cells[0].type == "small"
    assert out.cells[1] is nl.cells[1]
    assert stats["electrical_violations_before"] == stats["electrical_violations"] == 1


def test_area_recovery_packs_eight_lanes(library):
    lib = library
    for name, width in (("single", 1), ("bank8", 8)):
        lib.cells[name] = _ff(name, width)
    nl = Netlist("regs", ["clk", "d"], [f"q{i}" for i in range(8)], [
        NCell(f"ff{i}", "single", {"CLK": "clk", "D": "d", "Q": f"q{i}"}) for i in range(8)
    ], clock="clk")
    out, _, timing, _, stats = recover(nl, lib, nl, nl, Constraints(period=2), conflict_limit=5000)
    assert [c.type for c in out.cells] == ["bank8"]
    assert {c.pins["Q"] for c in timing.cells} == set(nl.outputs)
    assert stats["merged_bits"] == 8 and stats["lec"] == "EQUIVALENT"


def test_four_input_cut_is_factored_into_two_cells(library):
    library.cells.pop("slow")
    library.cells["and3"] = _gate("and3", "A & B & C", "ABC", 1.25, 0.09)
    nl = Netlist("factor", ["a", "b", "c", "d"], ["y"], [
        NCell("ab", "small", {"A": "a", "B": "b", "Y": "ab"}),
        NCell("abc", "small", {"A": "ab", "B": "c", "Y": "abc"}),
        NCell("abcd", "small", {"A": "abc", "B": "d", "Y": "y"}),
    ])
    out, _, _, _, stats = recover(nl, library, nl, nl, Constraints(period=2), conflict_limit=5000)
    assert {c.type for c in out.cells} == {"small", "and3"}
    assert stats["odc_rewrites"] == 1 and stats["lec"] == "EQUIVALENT"


def test_native_netlist_conversion_rejects_undriven_inputs(library):
    nl = Netlist("undriven", ["a"], ["out"], [
        NCell("gate", "small", {"A": "a", "B": "floating", "Y": "out"}),
    ])
    with pytest.raises(ValueError, match="undriven net"):
        native.netlist_to_aig(nl, library)


def test_recovery_rejects_alias_that_would_create_a_hold_violation(library):
    flop = _ff("single", 1)
    for arc in flop.pins["D"].arcs:
        if arc.timing_type == "hold_rising":
            arc.tables = {key: _table(0.04) for key in arc.tables}
    library.cells[flop.name] = flop
    nl = Netlist("hold", ["clk", "d"], ["q"], [
        NCell("buffer", "buf", {"A": "d", "Y": "buffered"}),
        NCell("reg", "single", {"CLK": "clk", "D": "buffered", "Q": "q"}),
    ], clock="clk")
    out, _, _, _, stats = recover(nl, library, nl, nl, Constraints(period=2), conflict_limit=5000)
    assert [c.name for c in out.cells] == ["buffer", "reg"]
    assert stats["buffer_collapses"] == 0 and stats["hold_wns_ns"] >= 0


@pytest.mark.parametrize("protected", [False, True])
def test_repairs_only_failing_capture_branch(library, protected):
    flop = _ff("single", 1)
    for arc in flop.pins["D"].arcs:
        if arc.timing_type == "hold_rising":
            arc.tables = {key: _table(0.04) for key in arc.tables}
    library.cells.update(single=flop, cheaper=_gate("cheaper", "A", "A", 0.5, 0.06))
    nl = Netlist("hold_repair", ["clk", "d", "a", "b"], ["q", "y", "late"], [
        NCell("capture", "single", {"CLK": "clk", "D": "d", "Q": "q"}, ("DONT_TOUCH",) if protected else ()),
        NCell("spare_drive", "big", {"A": "d", "B": "b", "Y": "y"}),
        NCell("late_path", "buf", {"A": "a", "Y": "late"}, ("NO_RETIME",)),
    ], clock="clk")
    out, _, _, _, stats = recover(nl, library, nl, nl, Constraints(period=2), conflict_limit=5000)
    assert stats["hold_wns_before_ns"] == pytest.approx(-0.04)
    if protected:
        assert out is nl and stats["hold_buffers"] == 0
        return
    cells = {c.name: c for c in out.cells}
    delay, = [c for c in out.cells if c.type == "cheaper"]
    assert delay.pins["A"] == "d" and cells["capture"].pins["D"] == delay.pins["Y"]
    assert cells["spare_drive"].pins["A"] == "d" and cells["spare_drive"].type == "small"
    assert stats["hold_buffers"] == 1 and stats["hold_wns_ns"] >= 0 and stats["lec"] == "EQUIVALENT"


def test_sky130_locks_near_critical_drives(library):
    library.name = "sky130_test"
    nl = Netlist("near_critical", ["a", "b"], ["y", "late"], [
        NCell("strong", "big", {"A": "a", "B": "b", "Y": "y"}),
        NCell("late_path", "inv", {"A": "a", "Y": "late"}, ("NO_RETIME",)),
    ])
    out, _, _, _, stats = recover(nl, library, nl, nl, Constraints(period=2), conflict_limit=5000)
    assert stats["critical_locked"] == 2 and out.cells[0] is nl.cells[0]


def test_sky130_splits_overloaded_launch_fanout_without_replacing_flop(library):
    library.name = "sky130_test"
    flop = _ff("single", 1)
    flop.pins["Q"].max_capacitance = 0.04
    launch = flop.pins["Q"].arcs[0].tables
    launch["cell_rise"] = launch["cell_fall"] = Table([0.05], [0.001, 0.1], [[0.02, 1.0]])
    buf = _gate("sky130_test__buf_16", "A", "A", 0.01, 0.03)
    gate = _gate("receiver", "A & B", "AB", 1, 0.07, cap=0.01)
    library.cells.update({cell.name: cell for cell in (flop, buf, gate)})
    outputs = [f"out{i}" for i in range(8)]
    sources = [f"source{i}" for i in range(8)]
    state = NCell("launch", flop.name, {"CLK": "clk", "D": "d", "Q": "q"})
    nl = Netlist("split", ["clk", "d", *sources], outputs, [state, *(
        NCell(net, gate.name, {"A": "q", "B": source, "Y": net}) for net, source in zip(outputs, sources)
    )], clock="clk")
    out, _, _, _, stats = recover(nl, library, nl, nl, Constraints(period=2, wire_model="none"),
                                  conflict_limit=5000, target_period=0.3)
    assert out.cells[0] is state
    assert stats["critical_splits"] > 1 and stats["lec"] == "EQUIVALENT"
    assert stats["electrical_violations_before"] == 1 and stats["electrical_violations"] == 0


def test_balanced_flow_maps_an_equivalent_shared_mux_decode(library):
    library.name = "asap7_test"
    graph = Aig()
    selects = [graph.new_input(f"s{i}") for i in range(3)]
    for word in range(8):
        bits = [graph.new_input(f"d{word}_{bit}") for bit in range(8)]
        for select in selects:
            bits = [graph.MUX(select, bits[i + 1], bits[i]) for i in range(0, len(bits), 2)]
        graph.add_output(f"y{word}", bits[0])
    result = run_flow(graph, library, triple_win=True, period=10, fast=True, prune=False,
                      effort=1, remap_iters=0, remap_chains=0)
    assert result["verified"] == "EQUIVALENT"
    assert any(start["start"] == "shared_mux_heavy" for start in result["start_trace"])
    assert result["area"] == round(result["netlist"].area(library), 3)


def test_asap7_switching_reduction_keeps_area_swap_accounting_strict(library):
    library.name = "asap7_test"
    strong = _gate("xor_x1", "A ^ B", "AB", 2.0, 0.05, cap=0.01)
    light = _gate("xor_xp33", "A ^ B", "AB", 2.0, 0.08, cap=0.001)
    library.cells.update({c.name: c for c in (strong, light)})
    nl = Netlist("power_recovery", ["a", "b", "c"], ["result", "late"], [
        NCell("xor", strong.name, {"A": "a", "B": "b", "Y": "result"}),
        NCell("baseline", "buf", {"A": "c", "Y": "late"}, ("DONT_TOUCH",)),
    ])
    candidate, _, _, _, stats = recover(nl, library, nl, nl, Constraints(period=2), conflict_limit=5000)
    assert candidate.cells[0].type == light.name and stats["lec"] == "EQUIVALENT"
    assert stats["power_swaps"] == 1 and stats["downsized"] == 0
    assert stats["area_after"] == stats["area_before"]


def test_hold_check_uses_reachable_data_slews(library):
    if getattr(native.load(), "evo_area_hold_tables", None) is None:
        pytest.skip("native kernel lacks per-edge hold tables")
    flop = _ff("single", 1)
    for arc in flop.pins["D"].arcs:
        if arc.timing_type == "hold_rising":
            arc.tables = {key: Table([0.05, 0.8], [0.05], [[-0.02], [0.9]]) for key in arc.tables}
    library.cells[flop.name] = flop
    nl = Netlist("hold_slew", ["clk", "d"], ["q"], [
        NCell("buffer", "buf", {"A": "d", "Y": "buffered"}),
        NCell("reg", "single", {"CLK": "clk", "D": "buffered", "Q": "q"}),
    ], clock="clk")
    out, _, _, _, stats = recover(nl, library, nl, nl, Constraints(period=2), conflict_limit=5000)
    assert [c.name for c in out.cells] == ["reg"]
    assert stats["buffer_collapses"] == 1 and stats["hold_wns_ns"] >= 0


def test_liberty_hold_table_normalizes_clock_first_axis():
    lib = parse_liberty("""
        library(test) {
            lu_table_template(clock_first) {
                variable_1 : related_pin_transition;
                variable_2 : constrained_pin_transition;
            }
            cell(reg) {
                pin(D) {
                    timing() {
                        related_pin : "CLK";
                        timing_type : hold_rising;
                        rise_constraint(clock_first) {
                            index_1("0.02, 0.05");
                            index_2("0.04, 0.4");
                            values("0.1, 0.9", "0.2, 1.0");
                        }
                    }
                }
            }
        }
    """)
    hold = lib.cells["reg"].pins["D"].arcs[0].tables["rise_constraint"]
    assert hold.lookup(0.04, 0.05) == pytest.approx(0.2)
    assert hold.lookup(0.4, 0.02) == pytest.approx(0.9)


def test_scan_packing_rewrites_lane_pins_and_keeps_chain_order(library):
    for name, width in (("scan_scalar", 1), ("scan_bank4", 4)):
        library.cells[name] = _ff(name, width, scan=True)
    source = Netlist("scan_regs", ["clk", "d", "se", "scan_in"], ["scan_out"], clock="clk")
    steps = []
    upstream = "scan_in"
    for i in range(4):
        source.cells.append(NCell(f"ff{i}", "scan_scalar",
                                  {"CLK": "clk", "D": "d", "SE": "se", "SI": upstream, "Q": f"q{i}"}))
        steps.append({"instance": f"ff{i}", "si": "SI", "so": "Q", "clock": "clk"})
        upstream = f"q{i}"
    source.aliases["scan_out"] = upstream
    metadata = {"scan_enable": "se", "scan_bits": 4, "chains": [
        {"name": "chain_0", "scan_in": "scan_in", "scan_out": "scan_out", "cells": steps}]}
    result, _, scan, stats = pack_scan(source, library, metadata, Constraints(period=2))
    assert stats["scan_merged_bits"] == 4
    packed, = result.cells
    assert [step["instance"] for step in scan["chains"][0]["cells"]] == [packed.name] * 4
    assert [step["si"] for step in scan["chains"][0]["cells"]] == [f"SI{i}" for i in range(4)]
    assert [packed.pins[f"SI{i}"] for i in range(4)] == ["scan_in", "q0", "q1", "q2"]
    assert result.resolve("scan_out") == "q3"
