import csv
import json
import shutil

import pytest

from benchmarks.run_industry_ppa import ABC, bench_verilog, main


def test_missing_benchmark_and_pdk_report_as_skipped(tmp_path):
    args = [
        "--bench-dir", str(tmp_path / "sources"), "--pdk-dir", str(tmp_path / "pdks"),
        "--suite", "iscas89", "--only", "s27", "--pdk", "ASAP7",
        "--out-dir", str(tmp_path / "reports"), "--work-dir", str(tmp_path / "work"),
    ]
    assert main(args) == 0
    with (tmp_path / "reports/industry_ppa_comparison.csv").open() as f:
        rows = list(csv.DictReader(f))
    assert [row["baseline"] for row in rows] == list(ABC)
    assert all(row["status"] == "SKIPPED" and row["design"] == "s27" and "Liberty" in row["detail"] for row in rows)


@pytest.mark.parametrize("tool, label", [("yosys", "Yosys"), ("abc", "ABC")])
def test_missing_tool_keeps_comparison_rows(tmp_path, tool, label):
    if tool == "abc" and not shutil.which("yosys"):
        pytest.skip("requires Yosys to run the EvoHDL arm")
    src = tmp_path / "and_gate.v"
    src.write_text("module and_gate(input a, b, output y); assign y = a & b; endmodule\n")
    manifest = tmp_path / "designs.json"
    manifest.write_text(json.dumps({"designs": [{
        "name": "and_gate", "top": "and_gate", "suite": "epfl", "files": [src.name],
    }]}))
    args = ["--manifest", str(manifest), "--pdk-dir", str(tmp_path / "pdks"), "--pdk", "SKY130",
            "--only", "and_gate", f"--{tool}", str(tmp_path / f"missing-{tool}"),
            "--out-dir", str(tmp_path / "reports"), "--work-dir", str(tmp_path / "work")]
    assert main(args) == 0
    with (tmp_path / "reports/industry_ppa_comparison.csv").open() as f:
        rows = list(csv.DictReader(f))
    assert [row["baseline"] for row in rows] == list(ABC)
    for row in rows:
        assert row["status"] == "SKIPPED" and f"{label} executable unavailable" in row["detail"]
        assert row["abc_lec"] == row["abc_cells"] == row["area_um2_delta_pct"] == ""
        if tool == "abc":
            assert row["evohdl_lec"] == "EQUIVALENT" and int(row["evohdl_cells"]) > 0
            assert float(row["evohdl_peak_rss_mb"]) == round(float(row["evohdl_peak_rss_mib"]) * 2**20 / 10**6, 2)
        else:
            assert row["evohdl_lec"] == row["evohdl_cells"] == ""


def test_bench_emits_explicit_dff_clock(tmp_path):
    src = tmp_path / "s27.bench"
    src.write_text("INPUT(a)\nOUTPUT(q)\nq = DFF(a)\n")
    text = bench_verilog(src, "s27", "CK")
    assert "input CK" in text
    assert "always @(posedge CK)" in text


@pytest.mark.skipif(not shutil.which("yosys") or not shutil.which("yosys-abc"), reason="requires Yosys and ABC")
def test_two_clock_domains_preserve_cut_points_and_hashes(tmp_path):
    src = tmp_path / "dual_clock.v"
    src.write_text("""
module dual_clock(input clk_a, clk_b, a, b, output y);
  reg q_a, q_b;
  always @(posedge clk_a) q_a <= a ^ b;
  always @(posedge clk_b) q_b <= a | b;
  assign y = q_a ^ q_b;
endmodule
""")
    manifest = tmp_path / "designs.json"
    manifest.write_text(json.dumps({"designs": [{
        "name": "dual_clock", "top": "dual_clock", "suite": "iscas89", "files": [src.name],
    }]}))
    checks = []
    for attempt in range(2):
        root = tmp_path / str(attempt)
        args = ["--manifest", str(manifest), "--pdk-dir", str(tmp_path / "pdks"), "--pdk", "SKY130",
                "--only", "dual_clock", "--abc-script", "dc2",
                "--out-dir", str(root / "reports"), "--work-dir", str(root / "work")]
        assert main(args) == 0
        with (root / "reports/industry_ppa_comparison.csv").open() as f:
            row, = csv.DictReader(f)
        assert row["status"] == "PARTIAL"  # No LEF in the test PDK directory.
        assert row["evohdl_lec"] == row["abc_lec"] == "EQUIVALENT"
        assert row["evohdl_lint"] == row["abc_lint"] == "PASS"
        assert row["clock_domains"] == row["state_cells"] == "2"
        checks.append((row["reference_sha256"], row["evohdl_netlist_sha256"], row["abc_netlist_sha256"]))
    assert checks[0] == checks[1]
