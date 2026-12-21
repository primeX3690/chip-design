"""Summarize completed paired measurements without imputing missing samples."""

import argparse
import csv
import json
import math
import statistics
from pathlib import Path

HERE = Path(__file__).resolve().parent


def value(row, field):
    text = row.get(field)
    return float(text) if text else None


def average_reduction(pairs, metric):
    samples = []
    for evo, abc in pairs:
        lhs, rhs = value(evo, metric), value(abc, metric)
        if lhs is not None and rhs:
            samples.append((1 - lhs / rhs) * 100)
    return (statistics.mean(samples), len(samples)) if samples else (None, 0)


def verified(row):
    return row.get("lec") == "PASS" and row.get("status") == "PASS"


def irregular_scaling_section(path):
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    lines = [
        "## Irregular scaling",
        "",
        f"Each workload is a single combinational AIG with {data['cases'][0]['inputs']:,} inputs, "
        f"{data['cases'][0]['outputs']:,} outputs, "
        "zero module instances, and exactly the stated number of structurally unique, output-reachable AND nodes. "
        "A fixed-seed LFSR drives XOR feedback taps, crossbar muxes, full-adder sum and carry logic, and "
        f"occasional long-range fan-ins. Both arms read the same binary AIGER and map to the same "
        f"{len(data['liberty_cells'])}-cell subset of SKY130 HD TT.",
        "",
        "| Live AIG ANDs | EvoHDL peak RSS (MiB) | EvoHDL wall (s) | EvoHDL result | Yosys + ABC peak RSS (MiB) | Yosys + ABC wall (s) | Yosys + ABC result |",
        "|---:|---:|---:|---|---:|---:|---|",
    ]
    for case in data["cases"]:
        evo, yosys = (case["arms"][arm] for arm in ("evohdl", "yosys_abc"))
        lines.append(f"| {case['and_nodes']:,} | {evo['peak_rss_bytes'] / 2**20:,.1f} | {evo['wall_s']:.3f} "
                     f"| {evo['status']} | {yosys['peak_rss_bytes'] / 2**20:,.1f} | {yosys['wall_s']:.3f} | {yosys['status']} |")
    early_stops = [f"{case['and_nodes']:,}" for case in data["cases"]
                   if not case["arms"]["yosys_abc"]["abc_pass_started"]]
    if early_stops:
        lines.extend(["", "Yosys stopped in the AIGER frontend before the ABC pass at "
                          f"{' and '.join(early_stops)} live ANDs."])
    guest_gib = data["guest_total_bytes"] / 2**30
    mapper = data["mapper"]
    lines.extend([
        "",
        f"The arms ran serially in an Ubuntu WSL2 guest with {guest_gib:.2f} GiB of usable RAM. "
        f"The host CPU was the {data['cpu']}. "
        f"The monitor used a {data['rss_limit_bytes'] / 10**9:g} GB process-tree RSS ceiling, a "
        f"{data['timeouts_s']['yosys_abc']} s Yosys wall-time ceiling, and a "
        f"{data['guest_reserve_bytes'] // 2**20} MiB guest-memory reserve. OOM (guest RAM guard) means the monitor "
        "stopped the arm to protect that reserve. RSS and time from stopped runs are observations through termination.",
        "",
        f"EvoHDL used one native packed SoA graph and its area mapper with {mapper['k']}-input cuts, "
        f"a per-node budget of {mapper['max_cuts']} matched cut, and {mapper['area_recovery_passes']} recovery pass. "
        "The Yosys flow runs `read_aiger` and the default `abc -liberty` recipe. Wall time includes input loading, "
        "library setup, mapping, and result checks or statistics. Peak RSS is the sampled process-tree total, with "
        "the EvoHDL worker's kernel high-water mark also captured. EvoHDL validates the realized cover against the "
        "input AIG on 64 deterministic vectors. This is a capacity benchmark without formal equivalence, "
        "PPA measurement, or mapped netlist file export.",
        "",
        "[Raw irregular measurements and input hashes](irregular_scaling_results.json) · "
        "[Reproduction](README.md#irregular-scaling)",
        "",
    ])
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, default=HERE / ".work",
                        help="Directory containing the tuning and proof checkpoints for the published CSV")
    parser.add_argument("--toolchain", help="Tool versions recorded for the published measurements")
    args = parser.parse_args()
    work = args.work_dir.resolve()
    with (HERE / "results.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    designs, scaling = {}, {}
    for row in rows:
        target = scaling if row["suite"] == "scale" else designs
        target.setdefault(row["design"], {})[row["arm"]] = row
    pairs = [(arms["evohdl"], arms["abc_liberty"]) for arms in designs.values()
             if all(verified(arms.get(arm, {})) for arm in ("evohdl", "abc_liberty"))]
    fallback_pairs = [name for name, arms in designs.items()
                      if verified(arms.get("evohdl", {})) and verified(arms.get("abc_fast", {}))
                      and not verified(arms.get("abc_liberty", {}))]
    training = []
    for case in work.glob("*/evohdl/tuning.json"):
        data = json.loads(case.read_text(encoding="utf-8"))
        if "winner" in data:
            training.append({"design": case.parent.parent.name, **data})
    training_path = (HERE if work == HERE / ".work" else work) / "tuning_results.json"
    if training:
        training_path.write_text(json.dumps(sorted(training, key=lambda item: item["design"]), indent=2) + "\n", encoding="utf-8")
    elif training_path.exists():
        training = json.loads(training_path.read_text(encoding="utf-8"))
    evo_proofs = sum(arms.get("evohdl", {}).get("lec") == "PASS" for arms in designs.values())
    coverage = (f"EvoHDL passed formal equivalence on {evo_proofs} of 23 public designs. "
                f"{len(pairs)} passed in both arms with the default ABC recipe. ")
    if fallback_pairs:
        coverage += f"Verified fast-recipe fallbacks bring comparison coverage to {len(pairs) + len(fallback_pairs)} of 23. "
    lines = ["# EvoHDL competitive synthesis benchmark", "", coverage +
             "The project suite covers 20 EPFL designs and three full RISC-V cores. The Liberty corner is SKY130 HD TT, 25 °C, 1.80 V."]
    if args.toolchain:
        lines.extend(["", f"Measurements used {args.toolchain}."])
    lines.extend(["", "## Measured results against Yosys + ABC", "",
                  "| Metric | Mean reduction vs ABC | Verified pairs with measurements |", "|---|---:|---:|"])
    for label, key in (("Cell area", "area_um2"), ("Estimated power", "power_mw"), ("Critical path", "critical_path_ns"),
                       ("Peak process-tree RSS", "peak_rss_mb"), ("Wall-clock time", "wall_s")):
        improvement, count = average_reduction(pairs, key)
        formatted = f"{improvement:+.2f}%" if improvement is not None else "Unavailable"
        lines.append(f"| {label} | {formatted} | {count} |")
    measured = [(evo, abc) for evo, abc in pairs
                if all(value(row, field) is not None for row in (evo, abc)
                       for field in ("area_um2", "power_mw", "wns_ns"))]
    if measured:
        totals = {}
        for key in ("area_um2", "power_mw"):
            baseline = sum(float(abc[key]) for _, abc in measured)
            if baseline > 0:
                totals[key] = 100 * (1 - sum(float(evo[key]) for evo, _ in measured) / baseline)
        if len(totals) == 2:
            lines.extend(["", f"Across the {len(measured)} fully measured pairs, the reduction in total cell area was "
                          f"{totals['area_um2']:+.2f}% and the reduction in total estimated power was {totals['power_mw']:+.2f}%."])
    timing_closed = [(evo, abc) for evo, abc in measured if min(float(evo["wns_ns"]), float(abc["wns_ns"])) >= 0]
    area, _ = average_reduction(timing_closed, "area_um2")
    power, _ = average_reduction(timing_closed, "power_mw")
    if len(timing_closed) == len(measured) and timing_closed:
        lines.extend(["", f"All {len(timing_closed)} measured pairs met the 50 ns constraint in both arms."])
    elif timing_closed:
        lines.extend(["", f"{len(timing_closed)} measured pairs met the 50 ns constraint in both arms. "
                      f"Their mean area and power reductions were {area:+.2f}% and {power:+.2f}%."])
    if len(timing_closed) < 23 or area is None or power is None or area < 5 or power < 5:
        lines.extend(["", "The suite-wide target is still open. It requires 100% formal equivalence, "
                      "timing closure, and at least 5% reduction in both mean cell area and estimated power."])
    timing_misses = [(name, arm, float(row["wns_ns"]))
                     for name, arms in sorted(designs.items()) for arm, row in sorted(arms.items())
                     if arm in ("evohdl", "abc_liberty") and verified(row)
                     and row.get("wns_ns") and float(row["wns_ns"]) < 0]
    if timing_misses:
        lines.extend(["", "| Design | Arm | Setup WNS (ns) |", "|---|---|---:|"])
        lines.extend(f"| {name} | {arm} | {slack:.3f} |" for name, arm, slack in timing_misses)

    pico = designs.get("picorv32", {})
    if all(verified(pico.get(arm, {})) for arm in ("evohdl", "abc_liberty")):
        lines.extend(["", "### PicoRV32", "",
                      "| Arm | Cells | Area (µm²) | Estimated power (mW) | Setup WNS (ns) | Formal |",
                      "|---|---:|---:|---:|---:|---|"])
        for arm, label in (("evohdl", "EvoHDL"), ("abc_liberty", "Yosys + ABC")):
            row = pico[arm]
            lines.append(f"| {label} | {row['cells']} | {row['area_um2']} | {row['power_mw']} | {row['wns_ns']} | {row['lec']} |")
    lines.extend(["", "Each design contributes equally. A negative reduction means EvoHDL used more of that metric.", "",
                  "Both arms use the same Yosys elaboration and register mapping. EvoHDL maps the logic using native area, delay, and power-aware search. "
                  "The reference arm uses the default `abc -liberty` mapping flow. Independent cut-point equivalence checks compare the emitted gates "
                  "at all primary outputs and state-cell inputs with the lowered RTL and preserve the same state-cell interface. "
                  "Undefined RTL bits use the same Yosys zero resolution in both arms. The large structural EPFL recovery runs use a shared direct "
                  "logic lowering profile. The CSV flags cases where the default ABC recipe ran on the exported BLIF.", "",
                  "OpenSTA uses a 50 ns period, zero input and output delay, 50 ps input transition, 10 fF output load, and 0.1 input activity. "
                  "The timing and power estimates precede placement and routing. Power is vectorless. Runtime and peak RSS include the monitored "
                  "end-to-end synthesis and proof worker. Peak RSS is a sampled aggregate in decimal MB. The worker stops at 2,600 MiB of aggregate "
                  "RSS or below 384 MiB of guest memory available. This host uses OpenSTA through its existing local container wrapper. "
                  "The sampled synthesis RSS covers the worker tree, and the wall time includes waiting for OpenSTA. "
                  "Runtime measurements reflect a shared WSL session. "
                  "Timing and power replays use the proved gate netlist by hash and retain the original synthesis worker runtime and memory measurements.", "",
                  "[Raw measurements](results.csv) · [Input hashes](source_manifest.json)", "",
                  "[EPFL benchmarks](https://github.com/lsils/benchmarks) · [SERV source](https://github.com/olofk/serv) · "
                  "[FemtoRV source](https://github.com/BrunoLevy/learn-fpga/tree/master/FemtoRV)", "",
                  "## Mapping changes", "",
                  "The earlier checked-in PicoRV32 comparison recorded 6,517 EvoHDL cells and 5,831 Yosys + ABC cells. "
                  "In that run, the EvoHDL cone used 544 clock inverters and the ABC cone used 93. EvoHDL also skipped Boolean "
                  "optimization on the full cone when tuning used a smaller window. The refreshed flow runs a bounded rewrite and "
                  "resubstitution pass on the full cone where its size permits, then uses Liberty area, leakage, and switching capacitance "
                  "to rank candidate cuts and equivalent pin bindings.", "",
                  "## Autonomous PPA search", "",
                  "The fixed seed and bounded trial counts require no tuning flags. The search uses EvoHDL’s cross-entropy population search, "
                  "tabular Q-learning, and Bayesian tuner. The area and power objective ranks timing-feasible candidates by squared cell area "
                  "and estimated switching power. For large logic cones, tuning uses a deterministic window before candidate evaluation on the full "
                  "cone at the design clock. The optimization shares mux select decoding where the same selector sequence drives a bank of complete "
                  "mux trees. On small, deep cones, OpenSTA compares covers of the original and optimized AIG before the final choice. "
                  "The complete emitted netlist must "
                  "pass the independent cut-point proof. The reported OpenSTA metrics use the same estimator for both arms.", ""])
    wins = [case for case in training if case["winner"] != "default"]
    lines.append(f"The search selected a tuned recipe on {len(wins)} of {len(training)} designs with a recorded winner.")
    training_reductions = []
    for case in training:
        scores = {candidate["recipe"]: candidate.get("cost", candidate.get("edap"))
                  for candidate in case.get("candidates", []) if candidate["lec"] == 1}
        if scores.get("default") and case["winner"] in scores:
            training_reductions.append(100 * (1 - scores[case["winner"]] / scores["default"]))
    if training_reductions and all(case.get("objective") != "area_power" for case in training):
        lines.extend(["", f"On the {len(training_reductions)} comparable training circuits or windows, the selected recipe reduced the native cost "
                      f"by {statistics.mean(training_reductions):.2f}% on average against EvoHDL’s default recipe. The full-design comparison uses OpenSTA."])
    incomplete = [(name, arm, row) for name, arms in sorted(designs.items()) for arm, row in sorted(arms.items())
                  if arm != "abc_fast" and not verified(row)]
    if incomplete:
        lines.extend(["", "## Incomplete comparisons", ""])
        for name, arm, row in incomplete:
            details = f"{row['status']} · equivalence {row['lec']}"
            if row.get("area_um2"):
                details += " · recovered netlist measurements recorded in the CSV"
            lines.append(f"- `{name}` / `{arm}` · {details}")
    manifest = HERE / "source_manifest.json"
    if manifest.exists():
        expected = json.loads(manifest.read_text(encoding="utf-8"))["designs"]
        pending = [f"`{name}` / `{arm}`" for name in sorted(expected)
                   for arm in ("evohdl", "abc_liberty") if arm not in designs.get(name, {})]
        if pending:
            lines.extend(["", "Arms awaiting a recorded result include " + ", ".join(pending) + "."])
    fast = [(name, arms["abc_fast"]) for name, arms in sorted(designs.items()) if "abc_fast" in arms]
    if fast:
        lines.extend(["", "## ABC fast-profile measurements", "",
                      "These additional rows use the documented Yosys fast Liberty recipe and have their own entries in the raw CSV. "
                      "The headline statistics use the default ABC recipe. "
                      "[Yosys ABC documentation](https://yosyshq.readthedocs.io/projects/yosys/en/v0.53/cmd/abc.html)", ""])
        lines.extend(["| Design | Fast arm status | Formal | EvoHDL area reduction | EvoHDL power reduction |",
                      "|---|---|---|---:|---:|"])
        for name, abc in fast:
            evo = designs[name].get("evohdl", {})
            pair = [(evo, abc)] if verified(evo) and verified(abc) else []
            reductions = [average_reduction(pair, field)[0] for field in ("area_um2", "power_mw")]
            area, power = (f"{reduction:+.2f}%" if reduction is not None else "Unavailable"
                           for reduction in reductions)
            lines.append(f"| {name} | {abc['status']} | {abc['lec']} | {area} | {power} |")
    timeouts = []
    for arm, label in (("abc_liberty", "default ABC"), ("abc_fast", "fast ABC")):
        log = work / "hyp" / arm / "recover-abc.log"
        if (log.exists() and "Timed out after 420 seconds." in log.read_text(encoding="utf-8", errors="replace")
                and not verified(designs.get("hyp", {}).get(arm, {}))):
            timeouts.append(label)
    if timeouts:
        lines.extend(["", f"The {' and '.join(timeouts)} `hyp` mapping replays reached the 420-second ABC AIG equivalence limit. "
                      "The recovered netlist measurements carry an unknown proof verdict."])
    lines.extend(["", "## Controlled capacity sweep", "",
                  "The same MAC16 AIG tile is replicated with independent inputs in both arms. EvoHDL synthesizes the shared module once and streams "
                  "the hierarchy. The flat arm expands the same logic before mapping. This measures repeated-structure scaling. Each nominal gate "
                  "point rounds down to the nearest complete tile. `BLOCK_PASS` covers the unique module, with sampled simulation across the emitted hierarchy.", "",
                  "| AIG AND nodes | Streaming peak MB / wall s | Flat peak MB / wall s | Flat / streaming memory | Flat / streaming wall time |",
                  "|---:|---:|---:|---:|---:|"])
    ratios, time_ratios, streaming = [], [], []
    for arms in sorted(scaling.values(), key=lambda a: int(next(iter(a.values()))["scale_ands"])):
        evo = arms.get("streaming", {})
        abc = arms.get("flat_abc", {})
        def measurement(row):
            return f"{row['peak_rss_mb']} / {row['wall_s']} ({row['status']})" if row else "Pending"
        ratio = time_ratio = None
        if evo.get("status") == abc.get("status") == "PASS":
            ratio = value(abc, "peak_rss_mb") / value(evo, "peak_rss_mb")
            time_ratio = value(abc, "wall_s") / value(evo, "wall_s")
            ratios.append(ratio)
            time_ratios.append(time_ratio)
        if evo.get("status") == "PASS":
            streaming.append((value(evo, "scale_ands"), value(evo, "peak_rss_mb")))
        lines.append(f"| {int((evo or abc)['scale_ands']):,} | {measurement(evo)} | {measurement(abc)} | "
                     f"{f'{ratio:.2f}×' if ratio else 'Unavailable'} | {f'{time_ratio:.2f}×' if time_ratio else 'Unavailable'} |")
    if len(streaming) > 1:
        (start_nodes, start_rss), (end_nodes, end_rss) = streaming[0], streaming[-1]
        exponent = math.log(end_rss / start_rss) / math.log(end_nodes / start_nodes)
        lines.extend(["", f"The completed streaming endpoints grew {end_nodes / start_nodes:,.1f}× in AIG size and "
                      f"{end_rss / start_rss:.2f}× in peak RSS. The observed endpoint exponent was {exponent:.3f}."])
    ratio_text = (f"The largest completed ratios were {max(ratios):.2f}× for memory and {max(time_ratios):.2f}× for wall time. "
                  if ratios else "")
    assessment = ("The 100× memory and compute claims remain unverified."
                  if not ratios or max(ratios) < 100 else "The comparison reaches 100× memory on at least one completed scaling point.")
    lines.extend(["", ratio_text + "A stopped flat run provides a censored measurement. " + assessment, "",
                  "## Commercial baseline model", "",
                  "Synopsys and Cadence runs require licensed tools and matched constraints. The following what-if model applies the same hypothetical "
                  "improvements to either vendor’s ABC-based proxy. A positive figure is the mean remaining EvoHDL reduction. Values are scenario "
                  "outputs from the measured pairs and carry no vendor performance estimate.", "",
                  "| Hypothetical vendor improvement over ABC | Modeled EvoHDL area reduction | Modeled EvoHDL power reduction |",
                  "|---:|---:|---:|"])
    for assumed in (0, 5, 10, 15):
        cells = [f"{assumed}%"]
        for label in ("area_um2", "power_mw"):
            reduction, _ = average_reduction(pairs, label)
            cells.append(f"{100 * (1 - (1 - reduction / 100) / (1 - assumed / 100)):+.2f}%" if reduction is not None else "Unavailable")
        lines.append("| " + " | ".join(cells) + " |")
    lines.extend(["", "## Reproduce", "", "Run from the repository root with Yosys, ABC and OpenSTA on `PATH`. "
                  "The suite uses the staged native library built by the PicoRV32 bootstrap. Supply a separate scratch volume for large intermediate files. "
                  "`--cached-sta` uses the locally installed LibreLane tool image on hosts without a standalone OpenSTA binary.",
                  "", "```sh", "bash tapeout_picorv32/bootstrap.sh",
                  "python3 benchmarks/competitive_suite/run_suite.py \\",
                  "  --work-dir benchmarks/competitive_suite/.work/recheck --scratch-dir /path/to/scratch",
                  "```", "", "The recheck directory contains the resulting CSV and proof logs.", ""])
    lines.extend(["To reprove the published PicoRV32 netlist against RTL, run", "", "```sh",
                  "python3 tapeout_picorv32/synthesize.py --arm evohdl --work tapeout_picorv32/.work/rtl-check \\",
                  "  --check-netlist tapeout_picorv32/netlist/picorv32_evohdl.v", "```", ""])
    lines.extend(irregular_scaling_section(HERE / "irregular_scaling_results.json"))
    (HERE / "SYNOPSYS_CHALLENGER_REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
