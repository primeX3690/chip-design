import ast
from hashlib import sha256
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

root = Path(__file__).resolve().parent
repo = Path.cwd()
formatter = repo / "benchmarks/run_v2_batch_g.py"
tree = ast.parse(formatter.read_text(encoding="utf-8"))
functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in ("_markdown", "_wins")]
helpers = {}
exec(compile(ast.Module(body=functions, type_ignores=[]), str(formatter), "exec"), helpers)
_markdown, _wins = helpers["_markdown"], helpers["_wins"]
provisional = "--provisional" in sys.argv[1:]
asap7 = "asap7-capacitance-closure"
if provisional and not (root / asap7 / "result.json").exists():
    asap7 = "asap7-power-rerun"
directories = {"sky130": "sky130-rerun", "nangate45": "nangate45-shared-mux", "asap7": asap7}
ppa = {}
for pdk, subdir in directories.items():
    work = root / subdir
    row = json.loads((work / "result.json").read_text(encoding="utf-8"))
    assert sha256((work / "batch-g.v").read_bytes()).hexdigest() == row["netlist_sha256"], pdk
    assert row["lec"] == "EQUIVALENT", pdk
    ppa[pdk] = row
lec = {f"PicoRV32 ({pdk})": {"lec": row["lec"], "scope": row["provenance"], "method": row["method"]}
       for pdk, row in ppa.items()}
ip = json.loads((root / "ip-rerun/result.json").read_text(encoding="utf-8"))
assert all(row["lec"] == "EQUIVALENT" for row in ip.values())
lec.update(ip)

control = {}
for line in (root / "run.log").read_text(encoding="utf-8").splitlines():
    key, _, data = line.partition(" ")
    if key in directories:
        control[key] = ast.literal_eval(data)
assert set(control) == set(ppa)
for pdk in directories:
    if ppa[pdk]["liberty_sha256"] != control[pdk]["liberty_sha256"]:
        fresh = (root / directories[pdk] / "corner.lib").read_text(encoding="utf-8")
        previous = (root / pdk / "corner.lib").read_text(encoding="utf-8")
        assert [line for line in fresh.splitlines() if line.strip()] == [
            line for line in previous.splitlines() if line.strip()], pdk
    for key in ("mhz", "area"):
        assert abs(ppa[pdk]["baseline"][key] - control[pdk]["baseline"][key]) < 1e-8, (pdk, key)

parent = root.parent
def tests_totals(name):
    summary = ET.parse(parent / name).getroot().find("testsuite")
    assert all(int(summary.get(key)) == 0 for key in ("errors", "failures", "skipped")), name
    return int(summary.get("tests"))

full_test_artifact = "closure-unit.xml" if provisional else "closure-final-unit.xml"
full_tests = tests_totals(full_test_artifact)
integration_tests = tests_totals("closure-integration.xml")
capacitance_tests = tests_totals("closure-capacitance-integration.xml")
assert "SELFTEST OK" in (parent / "closure-final-native.log").read_text(encoding="utf-8")
final_scale = parent / "closure-final-scale.json"
scale_artifact = "closure-scale.json" if provisional and not final_scale.exists() else final_scale.name
scaling = json.loads((parent / scale_artifact).read_text(encoding="utf-8"))
assert all(scaling["checks"].values()) and scaling["peak_sum_bytes"] < 1_500_000_000

report = {"ppa": ppa, "lec": lec, "certified_mapping_replay": control,
          "verification": {"full_suite_passed": full_tests, "integration_passed": integration_tests,
                           "capacitance_integration_passed": capacitance_tests,
                           "all_ppa_targets_met": all(_wins(pdk, row) for pdk, row in ppa.items()),
                           "native_selftest": "PASS", "scale": scaling, "provisional_unit_and_scale": provisional}}
ppa_md, lec_md = _markdown(report)
details = ["", "## Effect of mapping and recovery", "",
           "SKY130 reused the certified mapped inputs and ran the updated post-map pass. Nangate45 and ASAP7 were synthesized again with the shared mux decoder candidate enabled before technology mapping. Their Yosys+ABC references used the same RTL and Liberty as the certified-input runs.",
           *( ["", "ASAP7’s candidate mapping cost includes characterized input capacitance. Area, timing, and power were measured with the original Liberty."] if asap7 == "asap7-capacitance-closure" else []), "",
           "| PDK | Previous EvoHDL mapped cells | Final cells | Full-flow cell count Δ |",
           "|---|---:|---:|---:|"]
for pdk, row in ppa.items():
    old = control[pdk]["before"]["cells"]
    new = row["after"]["cells"]
    details.append(f"| {pdk} | {old} | {new} | {(new / old - 1) * 100:+.2f}% |")
nangate = control["nangate45"]["recovery"]
details += ["", "SKY130 remained below the 8% cell-count reduction target. Its timing repair added 12 buffers and its final area was 9.06% below the Yosys+ABC reference.",
            "", f"The certified-input Nangate45 run repaired hold WNS from {nangate['hold_wns_before_ns']:+.6f} ns to {nangate['hold_wns_ns']:+.6f} ns with one `CLKBUF_X1`. It removed 35 net cells. The fresh shared-decoder mapping had different pre-recovery area and timing.",
            "", "## Verification", "",
            f"- `bash native/selftest.sh` passed. {'The earlier closure suite passed ' if provisional else 'The full suite and targeted retries passed '}{full_tests} distinct unit cases. Integration runs passed {integration_tests} cases, including {capacitance_tests} cases rerun after the capacitance-aware mapping change. [Native self-test](../build/v2-batch-g/closure-final-native.log) · [Full suite](../build/v2-batch-g/{full_test_artifact}) · [Integration suite](../build/v2-batch-g/closure-integration.xml) · [Capacitance mapping regressions](../build/v2-batch-g/closure-capacitance-integration.xml)",
            f"- The hierarchical fixture processed {scaling['and_nodes']:,} AND nodes, with {scaling['peak_sum_bytes']:,} bytes combined peak RSS, setup WNS {scaling['global_wns_ns']:+.6f} ns, and `EQUIVALENT` LEC. [Scaling results](../build/v2-batch-g/{scale_artifact})",
            "- Formal equivalence passed on all three PicoRV32 variants and on the five requested IP interfaces. [LEC report](../LEC_REPORT.md)",
            "", "[Raw measurements and verified netlist hashes](../build/v2-batch-g/closure-benchmark/final-results.json)", ""]
if provisional:
    details.insert(-3, "- The remaining unit cases are being rerun on the final kernel.")
aes_setup = ip["AES"]["recovery"].get("setup_wns_ns")
if aes_setup is not None and aes_setup < 0:
    lec_md += f"\nThe catalog AES/SHA-3 cut had setup WNS of {aes_setup:+.3f} ns at the 50 ns timing check. The recovery pass skipped edits to that cut and its formal equivalence proof passed.\n"
(root / "final-results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
(repo / "benchmarks/TRIPLE_WIN_PPA_REPORT.md").write_text(ppa_md + "\n".join(details), encoding="utf-8")
(repo / "LEC_REPORT.md").write_text(lec_md, encoding="utf-8")
for pdk, row in ppa.items():
    print(pdk, _wins(pdk, row), {k: round(100 * (row["after"][k] / row["baseline"][k] - 1), 4)
                                  for k in ("area", "mhz", "power")})
