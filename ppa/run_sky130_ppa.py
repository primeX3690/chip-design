#!/usr/bin/env python3
"""Sky130 synthesis -> placement -> routing -> OpenSTA for baseline and RL-optimized netlists (LibreLane / OpenLane 2).

    python ppa/run_sky130_ppa.py --dry-run        # build inputs, prove equivalence, write configs, print commands
    python ppa/run_sky130_ppa.py                  # full run: needs Docker and `pip install librelane`

baseline      the RTL goes through the normal LibreLane flow (Yosys synthesis)
rl_optimized  the netlist from the in-repo RL flow, kept as is (SYNTH_ELABORATE_ONLY), then the same P&R and STA
Metrics are read from LibreLane's final/metrics.json only. If a run did not happen they stay null.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from evohdl.eda import native_hier as nh                                      # noqa: E402
from evohdl.eda.liberty import load_liberty                                   # noqa: E402
from evohdl.eda.netlist_read import read_verilog_netlist                      # noqa: E402
from evohdl.rl_ppa_agent import PPAEnv, RLAgent                               # noqa: E402
from ppa import tile_export as T                                              # noqa: E402
from scripts.make_verified import complete_ppa, main as make_verified         # noqa: E402
from verification.blif import write_blif                                    # noqa: E402
from verification.cec_checker import verify_aigs                              # noqa: E402

LIB = ROOT / "libs" / "sky130_hd_usable.lib"
FULL_LIB = ROOT / "libs" / "sky130_fd_sc_hd__tt_025C_1v80.lib"
PHYSICAL = re.compile(r"^\s*sky130_\w+__(fill|decap|tapvpwrvgnd|tap|diode)\w*\s.*?;\s*$", re.M | re.S)
METRICS = {"cell_area_um2": ("design__instance__area__stdcell", "design__instance__area"),
           "wns_ns": ("timing__setup__wns",), "worst_slack_ns": ("timing__setup__ws",),
           "tns_ns": ("timing__setup__tns",), "power_w": ("power__total",),
           "setup_violations": ("timing__setup_vio__count",), "hold_violations": ("timing__hold_vio__count",)}


def parse_metrics(m: dict) -> dict:
    return {k: next((m[n] for n in names if n in m), None) for k, names in METRICS.items()}


def config_for(top: str, clock, period: float, netlist_input: bool) -> dict:
    cfg = {"DESIGN_NAME": top, "VERILOG_FILES": f"dir::{top}.v", "CLOCK_PORT": clock, "CLOCK_PERIOD": period,
           "PDK": "sky130A", "STD_CELL_LIBRARY": "sky130_fd_sc_hd", "FP_SIZING": "relative", "FP_CORE_UTIL": 35,
           # Keep measured timing violations in the benchmark instead of aborting the flow.
           "SETUP_VIOLATION_CORNERS": [""], "HOLD_VIOLATION_CORNERS": [""]}
    if netlist_input:
        cfg["SYNTH_ELABORATE_ONLY"] = True
    return cfg


def rl_optimize(hl, nat, golden, top, work: Path, episodes: int, seed: int = 1):
    env = PPAEnv(hl, nat, dict(T.BASE_PARAMS), objective="edap", horizon=5, store_path=str(work / "rl.evt"))
    agent = RLAgent(seed=seed)
    summary = agent.train(env, episodes=episodes)
    k = agent.best["knobs"]
    params = agent.params_for(T.BASE_PARAMS, env.base["period_ns"])
    params.update(map_target=params["period"], size_target=params["period"], global_size=0)
    res, nl = T.synth_design(hl, nat, golden, params, str(work / "best.evt"), top)
    return summary, k, res, nl


def buffer_outputs(nl) -> None:
    """LibreLane rejects `assign` in a netlist: drive every aliased output port through a real buffer cell."""
    for o in nl.outputs:
        src = nl.aliases.pop(o, o)
        if src != o:
            nl.add_cell("sky130_fd_sc_hd__buf_1", {"A": src, "X": o})


def tie_constants(text: str) -> str:
    """Constant cell pins -> nets driven by one Sky130 tie cell (conb_1)."""
    if not re.search(r"\(1'b[01]\)", text):
        return text
    text = text.replace("(1'b0)", "(tie_lo_)").replace("(1'b1)", "(tie_hi_)")
    return text.replace("endmodule", "  wire tie_lo_;\n  wire tie_hi_;\n"
                        "  sky130_fd_sc_hd__conb_1 TIE_ (.HI(tie_hi_), .LO(tie_lo_));\nendmodule")


def untie(text: str) -> str:
    """For the equivalence checker only: read every conb_1 tie cell as the two constants it drives."""
    def constants(m):
        pins = dict(re.findall(r"\.(HI|LO)\s*\(\s*([^()]*?)\s*\)", m.group(1)))
        return "".join(f"assign {net} = 1'b{int(pin == 'HI')};\n" for pin, net in pins.items() if net)
    return re.sub(r"sky130_fd_sc_hd__conb_1\s+\S+\s*\(([^;]*)\)\s*;", constants, text)


def prepare(design: str, hl, lib, work: Path, episodes: int, period: float) -> dict:
    """Write baseline/ and rl_optimized/ run directories. Every netlist is proven before it is written."""
    work.mkdir(parents=True, exist_ok=True)
    if design == "rl_tile":
        top = "rl_tile"
        nat, golden = T.proxy_tile()
        source = T.aig_to_rtl(golden, top)
    elif design == "picorv32_alu":
        top = design
        source = (ROOT / "designs" / "seed" / "picorv32_alu.v").read_text()
        nat, golden = T.from_rtl(source, top)
    else:
        raise ValueError(f"unknown design {design}")
    summary, knobs, _, nl = rl_optimize(hl, nat, golden, top, work, episodes)
    buffer_outputs(nl)
    text = nl.to_verilog(lib)
    text = tie_constants(text)
    if re.search(r"\bassign\b|1'[bh][01]", text):
        raise RuntimeError(f"{design}: netlist still has assign statements or constant pins")
    v = verify_aigs(golden, read_verilog_netlist(untie(text), lib, top).to_aig(lib))  # re-read the FILE content
    if not v.passed:
        raise RuntimeError(f"{design}: exported netlist is not equivalent ({v.status}: {v.detail})")
    clock = "clk" if golden.latches else None
    for variant, body, is_netlist in (("baseline", source, False), ("rl_optimized", text, True)):
        d = work / variant
        d.mkdir(exist_ok=True)
        (d / f"{top}.v").write_text(body)
        (d / "config.json").write_text(json.dumps(config_for(top, clock, period, is_netlist), indent=2) + "\n")
    return {"top": top, "golden": golden, "knobs": knobs, "rl_proxy_improvement_pct": summary["improvement_pct"],
            "netlist_cec": v.status}


def flatten_bus_names(nl) -> None:
    """Bus bits `a[3]` of the routed netlist -> `a_3_`, the scalar names the golden logic uses."""
    def flat(n):
        return re.sub(r"\[(\d+)\]", r"_\1_", n)
    nl.inputs, nl.outputs = [flat(n) for n in nl.inputs], [flat(n) for n in nl.outputs]
    nl.aliases = {flat(k): flat(v) for k, v in nl.aliases.items()}
    for c in nl.cells:
        c.pins = {p: flat(n) for p, n in c.pins.items()}


def post_route_cec(run_dir: Path, top: str, golden, *, run_tag: str | None = None,
                   netlist_sha256: str | None = None, timeout: float = 120) -> tuple:
    """(status, reason): CEC of the final routed netlist against the golden logic."""
    files = ([run_dir / "runs" / run_tag / "final" / "nl" / f"{top}.nl.v"] if run_tag else
             sorted(run_dir.glob(f"runs/*/final/nl/{top}.nl.v"), key=lambda p: p.stat().st_mtime))
    if not files or not files[-1].is_file():
        return "UNKNOWN", "no final netlist"
    try:
        raw = files[-1].read_bytes()
        if netlist_sha256 and hashlib.sha256(raw).hexdigest() != netlist_sha256:
            return "UNKNOWN", "final netlist differs from the measured artifact"
        lib = load_liberty(str(FULL_LIB))
        text = PHYSICAL.sub("", raw.decode())
        text = re.sub(r"\\([A-Za-z_]\w*)\[(\d+)\]\s", r"\1_\2_ ", text)
        nl = read_verilog_netlist(untie(text), lib, top)
        flatten_bus_names(nl)
        flops = [cell for cell in nl.cells if lib.cells[cell.type].is_ff]
        if any(not cell.type.startswith("sky130_fd_sc_hd__dfxtp_") for cell in flops):
            return "UNKNOWN", "unsupported routed flip-flop type"
        output_count = len(nl.outputs)
        clock_nets = sorted({cell.pins["CLK"] for cell in flops})
        nl.outputs.extend(clock_nets)
        routed = nl.to_aig(lib)
        clock = dict(routed.inputs).get("clk")
        if any(lit != clock for _, lit in routed.outputs[output_count:]):
            return "UNKNOWN", "routed flip-flops do not all see the golden clock"
        del routed.outputs[output_count:]
        golden_state = {latch["name"]: latch["init"] for latch in golden.latches}
        routed_state = {latch["name"]: latch["init"] for latch in routed.latches}
        if golden_state != routed_state:
            return abc_sequential_cec(golden, routed, timeout)
        v = verify_aigs(golden, routed)
        return v.status, v.detail
    except Exception as exc:
        return "UNKNOWN", f"{type(exc).__name__}: {exc}"[:300]


def abc_sequential_cec(golden, routed, timeout: float) -> tuple[str, str]:
    for gold_ports, gate_ports in ((golden.inputs, routed.inputs), (golden.outputs, routed.outputs)):
        if sorted(name for name, _ in gold_ports) != sorted(name for name, _ in gate_ports):
            return "FAIL", "port mismatch"
    abc = shutil.which("yosys-abc") or shutil.which("abc")
    if not abc:
        return "UNKNOWN", "ABC is required when register names differ"
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "gold.blif").write_text(write_blif(golden))
        (work / "gate.blif").write_text(write_blif(routed))
        result = subprocess.run([abc, "-c", f"dsec -T {max(1, int(timeout))} gold.blif gate.blif"],
                                cwd=work, capture_output=True, text=True, timeout=timeout + 5)
    if result.returncode == 0 and re.search(r"^Networks are equivalent\.", result.stdout, re.M):
        return "PASS", "ABC dsec unbounded proof from the modeled initial state"
    if result.returncode == 0 and re.search(r"^Networks are NOT EQUIVALENT\b", result.stdout, re.M):
        return "FAIL", "ABC dsec found a difference from the modeled initial state"
    return "UNKNOWN", (result.stderr or result.stdout).strip()[-300:]


def error_summary(stdout: str, stderr: str, limit: int = 1500) -> str:
    """The lines that explain a failure. Notices that start with WARNING are never reported as the error."""
    ansi = re.compile(r"\x1b\[[0-9;]*m")
    lines = [ansi.sub("", x).rstrip() for x in (stdout + "\n" + stderr).splitlines()]
    lines = [x for x in lines if x.strip() and not re.match(r"\s*\[?WARNING\b", x)]
    for i, x in enumerate(lines):                # LibreLane wraps its final message over several lines
        if "running the flow" in x:
            return "\n".join(lines[i:])[:limit]
    errors = [x for x in lines if re.search(r"\bERROR\b|\bCRITICAL\b|Error:|Exception:", x)]
    return "\n".join((errors or lines)[-15:])[-limit:]


def run_librelane(run_dir: Path, pdk_root: str, timeout: float) -> dict:
    """Exit code and a NEW final/metrics.json decide the status; text on stderr alone never fails a run."""
    cmd = [sys.executable, "-m", "librelane", "--docker-no-tty", "--docker-mount", str(run_dir),
           "--dockerized",   # container options must come before --dockerized
           "--pdk-root", str(Path(pdk_root).expanduser()),
           str(run_dir / "config.json")]

    def snapshot() -> dict:
        return {p: p.stat().st_mtime_ns for p in run_dir.glob("runs/*/final/metrics.json")}

    before = snapshot()                          # metrics left by an earlier run must not count
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout)
    log = run_dir / "librelane.log"
    log.write_text(r.stdout + r.stderr)
    after = snapshot()
    fresh = sorted((p for p in after if after[p] != before.get(p)), key=after.get)
    metrics = {}
    if fresh:
        final = fresh[-1].parent
        metrics = parse_metrics(json.loads(fresh[-1].read_text()))
        metrics["run_tag"] = final.parent.name
        netlist = final / "nl" / f"{run_dir.parent.name}.nl.v"
        if netlist.is_file():
            metrics["netlist_sha256"] = hashlib.sha256(netlist.read_bytes()).hexdigest()
    if r.returncode == 0 and fresh and complete_ppa(metrics):
        return {"status": "OK", **metrics}
    reason = f"exit code {r.returncode}"
    if not fresh:
        reason += ", no new final/metrics.json"
    elif not complete_ppa(metrics):
        reason += ", missing or invalid PPA measurements"
    return {"status": "FLOW_ERROR" if fresh else "FAILED", **metrics,
            "error": f"{reason}\n{error_summary(r.stdout, r.stderr)}", "log": str(log)}


def missing_tools() -> list:
    out = [] if shutil.which("docker") else ["docker"]
    try:
        import librelane  # noqa: F401
    except ImportError:
        out.append("librelane (pip install librelane)")
    return out


def markdown(rows: list) -> str:
    def f(v):
        return "-" if v is None else f"{v:.6g}"
    out = ["# Sky130 PPA: baseline vs RL-optimized (LibreLane P&R + OpenSTA)", "",
           "A row is a result only with status OK AND post-route CEC PASS. `-` means not measured.", "",
           "| design | variant | status | post-route CEC | cell area um2 | WNS ns | TNS ns | power W |",
           "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        out.append(f"| {r['design']} | {r['variant']} | {r['status']} | {r.get('post_route_cec', '-')} | "
                   f"{f(r.get('cell_area_um2'))} | {f(r.get('wns_ns'))} | {f(r.get('tns_ns'))} | {f(r.get('power_w'))} |")
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--designs", default="rl_tile,picorv32_alu")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--defer-cec", action="store_true", help="verify the routed rows with verify_post_route_cec.py")
    ap.add_argument("--episodes", type=int, default=6)
    ap.add_argument("--period", type=float, default=10.0)
    ap.add_argument("--pdk-root", default="~/.ciel")
    ap.add_argument("--timeout", type=float, default=14400)
    ap.add_argument("--work", default=str(ROOT / "build" / "sky130_ppa"))
    ap.add_argument("--out", default=str(ROOT / "benchmarks" / "sky130_ppa_results.json"))
    ap.add_argument("--checkpoint", type=Path, help="save completed rows after each variant")
    a = ap.parse_args(argv)
    if a.checkpoint and a.checkpoint.resolve() == Path(a.out).resolve():
        ap.error("--checkpoint must differ from --out")
    missing = missing_tools()
    if missing and not a.dry_run:
        print("cannot run the flow, missing: " + ", ".join(missing) + " (use --dry-run to validate)", file=sys.stderr)
        return 2
    lib = load_liberty(str(LIB))
    hl = nh.HierLib(lib)
    data = {"dry_run": a.dry_run, "clock_period_ns": a.period, "pdk": "sky130A", "rows": []}
    if a.checkpoint:
        a.checkpoint.parent.mkdir(parents=True, exist_ok=True)
    rows = data["rows"]
    for design in a.designs.split(","):
        work = Path(a.work).resolve() / design
        info = prepare(design, hl, lib, work, a.episodes, a.period)
        for variant in ("baseline", "rl_optimized"):
            row = {"design": design, "variant": variant, "status": "NOT_RUN",
                   **{k: None for k in METRICS}, "post_route_cec": "NOT_RUN"}
            if variant == "rl_optimized":
                row.update(pre_layout_cec=info["netlist_cec"], rl_knobs=info["knobs"],
                           rl_proxy_edap_improvement_pct=round(info["rl_proxy_improvement_pct"], 2))
            if a.dry_run:
                print(f"[dry-run] {design}/{variant}: python -m librelane --docker-no-tty --dockerized --pdk-root {a.pdk_root} "
                      f"{work / variant / 'config.json'}")
            else:
                try:
                    row.update(run_librelane(work / variant, a.pdk_root, a.timeout))
                except subprocess.TimeoutExpired:
                    row.update(status="FAILED", error="timeout")
                if row["status"] == "OK" and not a.defer_cec:
                    row["post_route_cec"], row["cec_detail"] = post_route_cec(
                        work / variant, info["top"], info["golden"], run_tag=row["run_tag"],
                        netlist_sha256=row.get("netlist_sha256"))
                    print(f"[CEC {row['post_route_cec']}] {design}/{variant}: {row['cec_detail']}")
            if row["status"] in ("FAILED", "FLOW_ERROR"):
                print(f"[{row['status']}] {design}/{variant}: {row.get('error')}\nfull log: {row.get('log', '-')}",
                      file=sys.stderr)
            rows.append(row)
            if a.checkpoint:
                temporary = a.checkpoint.with_suffix(a.checkpoint.suffix + ".tmp")
                temporary.write_text(json.dumps({**data, "complete": False}, indent=1) + "\n")
                temporary.replace(a.checkpoint)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({**data, "complete": True}, indent=1) + "\n")
    out.with_suffix(".md").write_text(markdown(rows))
    if not a.dry_run and not a.defer_cec and out.resolve() == ROOT / "benchmarks" / "sky130_ppa_results.json":
        make_verified()
    return 0 if a.dry_run or all(r["status"] == "OK" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
