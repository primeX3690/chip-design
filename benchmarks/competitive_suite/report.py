"""Summarize completed paired measurements without imputing missing samples."""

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


def main():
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
    for case in (HERE / ".work").glob("*/evohdl/tuning.json"):
        data = json.loads(case.read_text(encoding="utf-8"))
        if "winner" in data:
            training.append({"design": case.parent.parent.name, **data})
    training_path = HERE / "tuning_results.json"
    if training:
        training_path.write_text(json.dumps(sorted(training, key=lambda item: item["design"]), indent=2) + "\n", encoding="utf-8")
    elif training_path.exists():
        training = json.loads(training_path.read_text(encoding="utf-8"))
    lines = ["# EvoHDL competitive synthesis benchmark", "",
             f"{len(pairs)} of 23 public designs passed equivalence in both arms with the default ABC recipe. "
             f"Verified fast-recipe fallbacks bring comparison coverage to {len(pairs) + len(fallback_pairs)} of 23. "
             "The project suite covers 20 EPFL designs and three full RISC-V cores. The Liberty corner is SKY130 HD TT, 25 °C, 1.80 V.", "",
             "## Measured results against Yosys + ABC", "",
             "| Metric | Mean reduction vs ABC | Verified pairs with measurements |", "|---|---:|---:|"]
    for label, key in (("Cell area", "area_um2"), ("Estimated power", "power_mw"), ("Critical path", "critical_path_ns"),
                       ("Peak process-tree RSS", "peak_rss_mb"), ("Wall-clock time", "wall_s")):
        improvement, count = average_reduction(pairs, key)
        formatted = f"{improvement:+.2f}%" if improvement is not None else "Unavailable"
        lines.append(f"| {label} | {formatted} | {count} |")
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
                  "The sampled synthesis RSS covers the worker tree, and the wall time includes waiting for OpenSTA. Jobs overlapped with the "
                  "physical run, so runtime measurements reflect this shared WSL session. Timing and power replays use the proved gate netlist "
                  "by hash and retain the original synthesis worker runtime and memory measurements.", "",
                  "[Raw measurements](results.csv) · [Input hashes](source_manifest.json) · [Tuning records](tuning_results.json)", "",
                  "[EPFL benchmarks](https://github.com/lsils/benchmarks) · [SERV source](https://github.com/olofk/serv) · "
                  "[FemtoRV source](https://github.com/BrunoLevy/learn-fpga/tree/master/FemtoRV)", "",
                  "## Autonomous PPA search", "",
                  "The fixed seed and bounded trial counts require no tuning flags. The search uses EvoHDL’s cross-entropy population search, "
                  "tabular Q-learning, and Bayesian tuner. It scores the native candidates with power × delay² × area and emits the top "
                  "candidate that passed native proof. For large logic cones, the tuning trials use a deterministic window of the design's AIG, "
                  "then transfer the selected mapper and sizing weights to the full cone at the design clock. The complete emitted netlist must "
                  "pass the independent cut-point proof. The reported OpenSTA metrics use the same estimator for both arms.", ""])
    wins = [case for case in training if case["winner"] != "default"]
    lines.append(f"The search selected a tuned recipe on {len(wins)} of {len(training)} designs with a recorded winner.")
    training_reductions = []
    for case in training:
        scores = {candidate["recipe"]: candidate["edap"] for candidate in case.get("candidates", []) if candidate["lec"] == 1}
        if scores.get("default") and case["winner"] in scores:
            training_reductions.append(100 * (1 - scores[case["winner"]] / scores["default"]))
    if training_reductions:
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
    fast = [(name, arms["abc_fast"]) for name, arms in sorted(designs.items()) if "abc_fast" in arms]
    if fast:
        lines.extend(["", "## ABC fast-profile measurements", "",
                      "These additional rows use the documented Yosys fast Liberty recipe and have their own entries in the raw CSV. "
                      "The headline statistics use the default ABC recipe. "
                      "[Yosys ABC documentation](https://yosyshq.readthedocs.io/projects/yosys/en/v0.53/cmd/abc.html)", ""])
        lines.extend(f"- `{name}` · {row['status']} · equivalence {row['lec']}" for name, row in fast)
    timeouts = []
    for arm, label in (("abc_liberty", "default ABC"), ("abc_fast", "fast ABC")):
        log = HERE / ".work/hyp" / arm / "recover-abc.log"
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
                  "python3 benchmarks/competitive_suite/run_suite.py --resume --scratch-dir /path/to/scratch",
                  "python3 benchmarks/competitive_suite/scale.py",
                  "python3 benchmarks/competitive_suite/report.py", "```", ""])
    (HERE / "SYNOPSYS_CHALLENGER_REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
