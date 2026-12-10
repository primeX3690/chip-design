import json

import pytest

from evohdl.eda import native_hier as nh

pytestmark = pytest.mark.skipif(not nh.available(), reason="native kernel not built")


def test_dry_run_exports_verified_netlists_and_reports_no_numbers(tmp_path):
    from ppa import run_sky130_ppa as P
    out = tmp_path / "r.json"
    assert P.main(["--dry-run", "--designs", "picorv32_alu,rl_tile", "--episodes", "1",
                   "--work", str(tmp_path / "w"), "--out", str(out)]) == 0
    rows = json.loads(out.read_text())["rows"]
    assert len(rows) == 4 and all(r["status"] == "NOT_RUN" and r["cell_area_um2"] is None for r in rows)
    assert all(r["pre_layout_cec"] == "PASS" for r in rows if r["variant"] == "rl_optimized")
    cfg = json.loads((tmp_path / "w" / "rl_tile" / "rl_optimized" / "config.json").read_text())
    assert cfg["SYNTH_ELABORATE_ONLY"] and cfg["CLOCK_PORT"] == "clk"


def test_metric_parsing():
    from ppa.run_sky130_ppa import parse_metrics
    m = parse_metrics({"design__instance__area__stdcell": 5.0, "timing__setup__wns": -0.1,
                       "timing__setup__tns": -1.0, "power__total": 1e-3})
    assert (m["cell_area_um2"], m["wns_ns"], m["tns_ns"], m["power_w"]) == (5.0, -0.1, -1.0, 1e-3)


def test_post_route_cec_rejects_a_different_measured_artifact(tmp_path):
    from ppa import run_sky130_ppa as P

    netlist = tmp_path / "runs" / "measured" / "final" / "nl" / "top.nl.v"
    netlist.parent.mkdir(parents=True)
    netlist.write_text("module top; endmodule\n")
    assert P.post_route_cec(tmp_path, "top", None, run_tag="measured", netlist_sha256="0" * 64) == (
        "UNKNOWN", "final netlist differs from the measured artifact")
