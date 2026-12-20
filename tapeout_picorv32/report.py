"""Report measured synthesis, layout, and signoff for the two PicoRV32 arms."""

import argparse
import hashlib
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = HERE / ".work"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def verdict(metrics, keys, flow_result):
    for name in keys:
        if (count := metrics.get(name)) is not None:
            return f"{'PASS' if count == 0 else 'FAIL'} ({count})"
    return "Unavailable" if flow_result else "Pending"


def arm_data(arm, tag):
    logical = read_json(WORK / arm / "synthesis.json")
    run = HERE / "runs" / tag
    final = run / "final"
    latest = sorted(run.glob("*/state_out.json"))
    if not latest:
        latest = sorted(run.glob("*/state_in.json"))
    metrics = read_json(final / "metrics.json")
    if not metrics and latest:
        metrics = read_json(latest[-1]).get("metrics", {})
    gds = next(iter(sorted((final / "gds").glob("picorv32.gds"))), None)
    if gds is None:
        candidates = sorted(run.glob("*-magic-streamout/picorv32.gds"))
        if not candidates:
            candidates = sorted(run.glob("*-klayout-streamout/picorv32.gds"))
        gds = candidates[-1] if candidates else None
    if bbox := metrics.get("design__die__bbox"):
        x0, y0, x1, y1 = map(float, bbox.split())
        metrics["design__die__area"] = round((x1 - x0) * (y1 - y0), 6)
    return logical, metrics, gds, read_json(WORK / f"physical-{tag}.json")


def fmt(n):
    if isinstance(n, float):
        return f"{n:,.6f}".rstrip("0").rstrip(".")
    return f"{n:,}" if isinstance(n, int) else str(n or "Unavailable")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evo-tag", default="evohdl_signoff_final")
    parser.add_argument("--abc-tag", default="abc_signoff_final")
    options = parser.parse_args()
    arms = [arm_data("evohdl", options.evo_tag), arm_data("abc_liberty", options.abc_tag)]
    rows = []
    for label, field in (("Mapped cell count", "cells"), ("Mapped standard-cell area (µm²)", "area_um2"),
                         ("Pre-layout worst setup slack (ns)", "worst_slack_ns"),
                         ("Pre-layout WNS (ns)", "wns_ns"), ("Pre-layout estimated power (mW)", "power_mw"),
                         ("Formal cut-point equivalence", "lec")):
        rows.append([label, *(fmt(min(0, logical["worst_slack_ns"]))
                              if field == "wns_ns" and logical.get(field) is None and logical.get("worst_slack_ns") is not None
                              else fmt(logical.get(field)) for logical, *_ in arms)])
    rows.append(["EvoHDL native cut-point CEC", *(read_json(WORK / arm / "native-cec.json").get("status", "Unavailable")
                                                  for arm in ("evohdl", "abc_liberty"))])
    rows.append(["Floorplanned die area (µm²)", *(fmt(item[1].get("design__die__area")) for item in arms)])
    for label, keys in (("Routed die area (µm²)", ("design__die__area",)),
                        ("Routed instance count (including filler and taps)", ("design__instance__count",)),
                        ("Routed setup WNS (ns)", ("timing__setup__wns", "timing__setup__ws")),
                        ("Routed hold WNS (ns)", ("timing__hold__wns",)),
                        ("Routed estimated power (mW)", ("power__total", "power__total__corner:nom_tt_025C_1v80"))):
        numbers = []
        for _, metrics, gds, *_ in arms:
            n = next((metrics[k] for k in keys if isinstance(metrics.get(k), (int, float))), None)
            if label.startswith("Routed estimated power") and n is not None:
                n *= 1000
            if label.startswith("Routed setup WNS") and n is not None:
                n = min(0, n)
            if not gds:
                n = None
            numbers.append(fmt(n))
        rows.append([label, *numbers])
    for label, keys in (("TritonRoute rule checks", ("route__drc_errors",)),
                        ("Magic DRC", ("magic__drc_error__count",)),
                        ("KLayout DRC", ("klayout__drc_error__count",)),
                        ("Netgen LVS", ("design__lvs_error__count", "netgen__lvs_error__count")),
                        ("Magic/KLayout stream-out XOR", ("design__xor_difference__count",))):
        rows.append([label, *(verdict(metrics, keys, run_result) for _, metrics, _, run_result in arms)])
    rows.append(["Early OpenROAD power-grid markers", *(fmt(item[1].get("design__power_grid_violation__count")) for item in arms)])
    rows.append(["OpenROAD antenna-flagged nets", *(fmt(item[1].get("antenna__violating__nets")) for item in arms)])
    rows.append(["Physical flow status", *(item[3].get("status", "Pending") for item in arms)])
    rows.append(["Final invocation process-tree peak RSS (MB)", *(fmt(item[3].get("peak_rss_mb")) for item in arms)])
    rows.append(["GDSII output", *(f"[{'Final snapshot' if gds.parent.name == 'gds' else 'Streamed layout'}]"
                                   f"({gds.relative_to(HERE).as_posix()})" if gds else "Unavailable"
                                   for _, _, gds, *_ in arms)])
    report = ["# PicoRV32 SKY130 tape-out flow", "",
              "PicoRV32 uses the official full `picorv32` module at `ef203c2b0a3fb793280f5114941416c425c5b461` "
              "with its upstream parameter defaults. The flow targets SKY130 HD TT, 25 °C, 1.80 V, with a 50 ns clock "
              "and 35% floorplan utilization. OpenLane 2 uses `DRT_THREADS = 2` for detailed routing. "
              "[Upstream PicoRV32 RTL](https://github.com/YosysHQ/picorv32/blob/ef203c2b0a3fb793280f5114941416c425c5b461/picorv32.v)", "",
              "| Metric | EvoHDL | Yosys + ABC |", "|---|---:|---:|"]
    report.extend("| " + " | ".join(row) + " |" for row in rows)
    report.extend(["", "## Build and integration audit", "",
                   "- The unmodified `native/build.sh` compiled in a staging copy under this directory. "
                   "The synthesis commands load that library through `EVOHDL_NATIVE_LIB`.",
                   "- `integrations/openlane/evohdl_step.py` passes the flow’s Liberty to `python -m evohdl.eda synth --lib`. "
                   "`evohdl/eda/cli.py` defaults to `tiny_generic.lib` unless a library is supplied. PicoRV32’s Verilog preprocessor directives "
                   "trigger a frontend error in the direct CLI. `evohdl/self_improve_loop/openlane_runner.py` launches a containerized LibreLane "
                   "flow using the installed PDK. The repository’s older local benchmark harness explicitly selects `libs/sky130_hd_usable.lib`.",
                   "- This isolated flow targets the requested full `sky130_fd_sc_hd__tt_025C_1v80.lib`. Yosys elaborates RTL and maps the flop cells. "
                   "EvoHDL maps all combinational cones. The Yosys comparison uses default ABC Liberty mapping on the same cones. The cut-point proof "
                   "applies to all primary outputs and register inputs, with 1,598 matched state cells and a common resolution of RTL don't-cares. "
                   "The supplemental direct Yosys `equiv_induct` attempt on the EvoHDL netlist reached its time limit.",
                   "- OpenLane imports the proven mapped netlist. The handoff binds standard-cell tie and feedthrough buffer instances before floorplanning. "
                   "The isolated entry point also adapts pin placement and mid-PnR timing analysis to the installed OpenROAD API.", "",
                   "The execution used Ubuntu WSL2 with 3,581 MiB of guest RAM and 4,096 MiB of live swap. The OpenLane 2.3.10 Python wheel reused "
                   "the locally installed SKY130A PDK at revision `8afc8346a57fe1ab7934ba5a6056ea8b43078e71` and cached physical-design tools. "
                   "After the workspace disk guard stopped the earlier routes, the generated run directory moved to E: and the router began "
                   "saving per-iteration OpenDB checkpoints.", "",
                   "The first stream-out comparison found five EvoHDL and three baseline polygons, all on SKY130’s top-level placement and routing "
                   "boundary layer `235/4`. Magic emitted that marker at twice the DEF die size. The isolated stream-out step checks for that "
                   "specific rectangle and replaces the top-level marker with the DEF boundary. OpenLane then runs the full stream comparison, "
                   "DRC and LVS from each routed checkpoint.", "",
                   "Magic DRC and KLayout DRC check the streamed layout. Netgen LVS compares the powered netlist with Magic’s extraction from the "
                   "routed DEF and LEF views. This single-corner core implementation still has open OpenROAD antenna markers. "
                   "[OpenLane signoff checks](https://openlane2.readthedocs.io/en/stable/getting_started/newcomers/index.html#signoff-steps)", "",
                   "## Reproduce", "", "```bash", "bash tapeout_picorv32/bootstrap.sh", "bash tapeout_picorv32/run_synthesis.sh",
                   'export EVOHDL_NATIVE_LIB="$PWD/tapeout_picorv32/.work/native/evohdl_native.so"',
                   "python tapeout_picorv32/synthesize.py --arm evohdl --work tapeout_picorv32/.work/evohdl --check-native-cec",
                   "python tapeout_picorv32/synthesize.py --arm abc_liberty --work tapeout_picorv32/.work/abc_liberty --check-native-cec",
                   "python tapeout_picorv32/place_route.py --pdk-root /path/to/pdk --run-tag evohdl",
                   "python tapeout_picorv32/place_route.py --pdk-root /path/to/pdk --arm abc_liberty --run-tag abc_liberty",
                   "python tapeout_picorv32/report.py --evo-tag evohdl --abc-tag abc_liberty", "```", ""])
    report.extend(["The cached-tool launcher supports an external runs disk through `PICORV32_RUNS_DIR`. A detailed-routing restart "
                   "uses the original DRT `state_in.json` with `--resume-state` and `--from-step OpenROAD.DetailedRouting`. "
                   "Pass a saved `drt_iter*.odb` through `--router-checkpoint` to reuse detailed routing from that iteration. "
                   "[OpenROAD detailed-routing reference](https://openroad.readthedocs.io/en/latest/main/src/drt/README.html)", ""])
    for label, (_, _, gds, *_) in zip(("EvoHDL", "Yosys + ABC"), arms, strict=True):
        if gds:
            with gds.open("rb") as stream:
                digest = hashlib.sha256()
                for block in iter(lambda: stream.read(2**20), b""):
                    digest.update(block)
            report.append(f"- {label} GDSII is `{gds}` with SHA-256 `{digest.hexdigest()}`.")
    for label, tag in (("EvoHDL", options.evo_tag), ("Yosys + ABC", options.abc_tag)):
        run = HERE / "runs" / tag
        predecessor = tag.replace("_signoff_final", "_checkpoint")
        ir_log = next((log for root in (run, HERE / "runs" / predecessor)
                       for log in root.glob("*-openroad-irdropreport/openroad-irdropreport.log")), None)
        if ir_log:
            ir_text = ir_log.read_text(encoding="utf-8", errors="replace")
            connected = re.findall(r"All shapes on net (\w+) are connected", ir_text)
            if connected:
                report.append(f"- {label} post-route IR analysis reported connected power nets `{'`, `'.join(connected)}`. "
                              "The table retains the earlier power-grid checker metric.")
        previous = read_json(WORK / f"physical-{predecessor}.json")
        if predecessor != tag and previous:
            report.append(f"- {label} routing-through-signoff checkpoint invocation peaked at {fmt(previous['peak_rss_mb'])} MB RSS.")
        error_log = run / "error.log"
        if error_log.exists():
            for line in error_log.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.strip():
                    report.append(f"- {label} OpenLane diagnostic in [`{tag}/error.log`](runs/{tag}/error.log). `{line.strip()}`")
    (HERE / "TAPEOUT_REPORT.md").write_text("\n".join(report) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
