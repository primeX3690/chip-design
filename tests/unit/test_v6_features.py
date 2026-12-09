"""Tests for the v6 additions: speed variants, netlist reader, sizing, learned pruning, parallel starts, perturbed mapping."""
from pathlib import Path

import pytest

from evohdl.eda import selector
from evohdl.eda.elaborate import elaborate_variants
from evohdl.eda.flow import run_flow, verify
from evohdl.eda.liberty import load_liberty
from evohdl.eda.netlist_read import read_verilog_netlist
from evohdl.eda.sizing import size_for_timing
from evohdl.eda.sta import Constraints

ROOT = Path(__file__).resolve().parents[2]
_LIBPATH = ROOT / "libs" / "sky130_hd_usable.lib"      # not shipped in the slim package: run scripts/fetch_sky130 or copy it in
if not _LIBPATH.exists():
    pytest.skip("libs/sky130_hd_usable.lib not present", allow_module_level=True)
LIB = load_liberty(str(_LIBPATH))
ADDCMP = """module t(input [11:0] a, input [11:0] b, output [11:0] s, output lt, output eq);
  assign s = a + b; assign lt = a < b; assign eq = a == b;
endmodule"""


def test_speed_variants_equivalent():
    vs = elaborate_variants(ADDCMP, "t", speed=True)
    assert len(vs) >= 3
    for v in vs[1:]:
        assert verify(vs[0].cleanup(), v.cleanup()).status == "EQUIVALENT"


def test_netlist_reader_roundtrip():
    vs = elaborate_variants(ADDCMP, "t")
    r = run_flow(vs[0], LIB, "t", 1, "area", 5.0, alts=vs[1:])
    nl2 = read_verilog_netlist(r["netlist"].to_verilog(LIB), LIB, "t", unmangle=True)
    assert verify(vs[0].cleanup(), nl2.to_aig(LIB).cleanup()).status == "EQUIVALENT"
    assert abs(nl2.area(LIB) - r["netlist"].area(LIB)) < 1e-6


def test_delay_mode_sizing_keeps_function_and_not_slower():
    vs = elaborate_variants(ADDCMP, "t", speed=True)
    a = run_flow(vs[0], LIB, "t", 1, "area", 5.0, alts=vs[1:])
    d = run_flow(vs[0], LIB, "t", 1, "delay", 5.0, alts=vs[1:])
    assert d["verified"] == "EQUIVALENT"
    assert d["min_period"] <= a["min_period"] + 1e-9
    nl = d["netlist"]
    before = nl.area(LIB)
    info = size_for_timing(nl, LIB, Constraints(period=5.0))
    assert info["min_period_after"] <= info["min_period_before"] + 1e-9 and nl.area(LIB) >= before - 1e-9
    assert verify(vs[0].cleanup(), nl.to_aig(LIB).cleanup()).status == "EQUIVALENT"


def test_selector_fit_and_skip():
    rows = []
    for i in range(6):
        rows.append({"raw_ands": 500 + i, "starts": [{"start": "heavy", "area": 100.0}, {"start": "raw", "area": 130.0},
                                                      {"start": "xor_light", "area": 101.0}]})
    m = selector.fit(rows, 0.15)
    assert m["policy"][2] in ("no_raw", "no_raw_no_xor_light", "heavy_light_only", "heavy_only")
    sk = selector.skip_labels(500, ["heavy", "raw", "xor_raw", "v0_raw"], {"buckets": [0, 10 ** 9], "policy": ["no_raw"]})
    assert sk == {"raw", "xor_raw", "v0_raw"}


def test_parallel_starts_identical_to_sequential():
    vs = elaborate_variants(ADDCMP, "t")
    a = run_flow(vs[0], LIB, "t", 2, "area", 5.0, alts=vs[1:], jobs=1)
    b = run_flow(vs[0], LIB, "t", 2, "area", 5.0, alts=vs[1:], jobs=2)
    assert (a["area"], a["cells"], a["winning_start"]) == (b["area"], b["cells"], b["winning_start"])


def test_perturbed_mapping_never_worse_and_verified():
    vs = elaborate_variants(ADDCMP, "t")
    a = run_flow(vs[0], LIB, "t", 2, "area", 5.0, alts=vs[1:], perturb=False)
    b = run_flow(vs[0], LIB, "t", 2, "area", 5.0, alts=vs[1:], perturb=True)
    assert b["area"] <= a["area"] + 1e-9 and b["verified"] == "EQUIVALENT"


def test_fast_profile_verified():
    vs = elaborate_variants(ADDCMP, "t")
    r = run_flow(vs[0], LIB, "t", 2, "area", 5.0, alts=vs[1:], fast=True)
    assert r["verified"] == "EQUIVALENT"


def test_yosys_lec_bridge_positive_and_negative_control():
    import shutil
    if not shutil.which("yosys"):
        pytest.skip("yosys not installed")
    from evohdl.eda.lec import yosys_lec
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "t.v"
        f.write_text(ADDCMP)
        vs = elaborate_variants(ADDCMP, "t")
        nl = run_flow(vs[0], LIB, "t", 1, "area", 5.0, alts=vs[1:])["netlist"]
        assert yosys_lec([str(f)], "t", nl, LIB)[0] == "EQUIVALENT"
        swap = {"xnor2": "xor2", "xor2": "xnor2", "nand2": "nor2", "nor2": "nand2"}
        mutated = False
        for c in nl.cells:                                   # negative control: change one gate's function, same pins
            for a, b in swap.items():
                if f"__{a}_" in c.type:
                    c.type = c.type.replace(f"__{a}_", f"__{b}_")
                    mutated = True
                    break
            if mutated:
                break
        assert mutated
        assert yosys_lec([str(f)], "t", nl, LIB)[0] == "NOT_EQUIVALENT"


def test_hybrid_adders_equivalent_and_budget_pareto():
    from evohdl.eda.elaborate import elaborate_variants as ev
    src = "module a(input [15:0] x, input [15:0] y, output [15:0] s); assign s = x + y; endmodule"
    vs = ev(src, "a", speed=True)
    assert len(vs) >= 5                                   # ripple + sklansky + han-carlson + brent-kung + kogge-stone
    for v in vs[1:]:
        assert verify(vs[0].cleanup(), v.cleanup()).status == "EQUIVALENT"
    loose = run_flow(vs[0], LIB, "a", 1, "delay", 5.0, alts=vs[1:], target_period=50.0)
    fastest = run_flow(vs[0], LIB, "a", 1, "delay", 5.0, alts=vs[1:])
    assert loose["area"] < fastest["area"] and fastest["min_period"] < loose["min_period"]


def test_shifter_resource_sharing_variant_equivalent_and_smaller():
    src = """module dd(input [15:0] a, input [3:0] s, input [1:0] op, output reg [15:0] r);
      always @* case (op) 2'd0: r = a << s; 2'd1: r = a >> s; 2'd2: r = a + s; default: r = a ^ s; endcase
    endmodule"""
    vs = elaborate_variants(src, "dd")
    assert len(vs) >= 2
    shared = [v for v in vs[1:] if v.num_ands() < vs[0].num_ands() * 0.9]
    assert shared, "shared-shifter build should be clearly smaller"
    for v in vs[1:]:
        assert verify(vs[0].cleanup(), v.cleanup()).status == "EQUIVALENT"
    r = run_flow(vs[0], LIB, "dd", 1, "area", 5.0, alts=vs[1:])
    r0 = run_flow(vs[0], LIB, "dd", 1, "area", 5.0)
    assert r["verified"] == "EQUIVALENT" and r["area"] < r0["area"]


def test_nl_request_parser_english_and_hinglish():
    from evohdl.eda.synth_cmd import parse_request
    names = ["prime_alu32", "add16", "cmp16"]
    r = parse_request("Mera prime_alu32 4ns ke andar close karo aur area 1200 µm² se kam rakho", names)
    assert r["design"] == "prime_alu32" and r["period_ns"] == 4.0 and r["area_um2"] == 1200.0
    r = parse_request("make add16 faster than 800 ps with area under 500 um2", names)
    assert r["design"] == "add16" and abs(r["period_ns"] - 0.8) < 1e-9 and r["area_um2"] == 500.0
    assert parse_request("cmp16 ko tez banao", names)["prefer"] == "fast"


def test_nl_solver_reports_infeasible_honestly():
    from evohdl.eda.synth_cmd import solve
    src = "module a(input [7:0] x, input [7:0] y, output [7:0] s); assign s = x + y; endmodule"
    res = solve(src, "a", LIB, period_ns=0.01, area_um2=1.0)
    assert not res["verdict"]["met"] and res["verdict"]["reason"]
    ok = solve(src, "a", LIB, period_ns=50.0, area_um2=5000.0)
    assert ok["verdict"]["met"] and ok["best"]["verified"] == "EQUIVALENT"


def test_escaped_identifiers_lex():
    from evohdl.eda.elaborate import elaborate
    g = elaborate("module top(\\a[0] , \\a[1] , \\y );\n input \\a[0] , \\a[1] ;\n output \\y ;\n assign \\y = \\a[0] & \\a[1] ;\nendmodule", "top")
    assert g.num_ands() == 1
