"""Command line for the native EDA kernel:  python -m evohdl.eda <command> ..."""
from __future__ import annotations

import argparse
import sys
import json
from pathlib import Path

from evohdl.eda.aig import Aig
from evohdl.eda.bench_io import read_aag, read_bench, write_aag, write_bench
from evohdl.eda.benchmarks import BENCHMARKS
from evohdl.eda.cec import bmc_equiv, combinational_equiv, sequential_equiv_matched
from evohdl.eda.elaborate import elaborate
from evohdl.eda.flow import run_flow, run_flow_rtl, verify
from evohdl.eda.liberty import load_liberty
from evohdl.eda.opt import optimize
from evohdl.eda.regress import connect, find_regressions, format_table, record
from evohdl.eda.sta import analyze, estimate_power, format_report, parse_sdc, Constraints
from evohdl.eda.techmap import techmap
from evohdl.paths import REPO_ROOT

DEFAULT_LIB = REPO_ROOT / "libs" / "tiny_generic.lib"
DEFAULT_DB = REPO_ROOT / "benchmarks" / "eda_regression.db"


def load_design(path: str, top: str | None = None) -> Aig:
    p = Path(path)
    if p.suffix == ".aag":
        return read_aag(p.read_text())
    if p.suffix == ".bench":
        return read_bench(p.read_text(), p.stem)
    if p.suffix in (".v", ".sv"):
        top = top or p.stem
        return elaborate(p.read_text(), top)
    raise SystemExit(f"unsupported input type: {p.suffix} (use .v .sv .aag .bench)")


def _lib(args):
    return load_liberty(args.lib)


def cmd_elab(a):
    g = load_design(a.input, a.top)
    print("AIG:", g.stats())
    if a.out:
        Path(a.out).write_text(write_aag(g) if a.out.endswith(".aag") else write_bench(g))
        print("wrote", a.out)


def cmd_opt(a):
    g = load_design(a.input, a.top)
    o = optimize(g, effort=a.effort, log=print)
    r = verify(g, o)
    print(f"ANDs {g.num_ands()} -> {o.num_ands()}, depth {g.depth()} -> {o.depth()}; equivalence: {r.status} ({r.method})")
    if a.out:
        Path(a.out).write_text(write_aag(o))
    return 0 if r.status != "NOT_EQUIVALENT" else 1


def cmd_map(a):
    g = optimize(load_design(a.input, a.top), effort=a.effort)
    lib = _lib(a)
    nl = techmap(g, lib, a.objective, a.top or Path(a.input).stem)
    print("netlist:", nl.stats(lib))
    if a.out:
        Path(a.out).write_text(nl.to_verilog(lib))
        print("wrote", a.out)


def cmd_sta(a):
    lib = _lib(a)
    if getattr(a, "mapped", False):
        from evohdl.eda.phys_aware import read_timing_netlist
        nl = read_timing_netlist(a.input, a.top, lib)
    else:
        g = optimize(load_design(a.input, a.top), effort=a.effort)
        nl = techmap(g, lib, a.objective, a.top or Path(a.input).stem)
    cons = parse_sdc(Path(a.sdc).read_text(), nl) if a.sdc else Constraints(period=a.period, clock_port=nl.clock)
    parasitics = None
    if getattr(a, "floorplan", None) or getattr(a, "spef", None):
        from evohdl.eda.native_sta import analyze_native
        from evohdl.eda.phys_aware import timing_inputs
        parasitics, summary = timing_inputs(nl, lib, a.floorplan, a.spef)
        sta = analyze_native(nl, lib, cons, parasitics=parasitics)
        summary.update(native_wns_ns=sta.wns, native_min_period_ns=sta.min_period)
        print(json.dumps(summary))
    print(format_report(analyze(nl, lib, cons, parasitics=parasitics)))
    if getattr(a, "mapped", False):
        return 0
    pw = estimate_power(nl, lib, cons)
    print(f"\npower @ {pw['freq_MHz']:.0f} MHz: dynamic {pw['dynamic_uW']:.3f} uW + leakage {pw['leakage_uW']:.3f} uW "
          f"(avg activity {pw['avg_activity']:.3f})")


def cmd_cec(a):
    x, y = load_design(a.a, a.top), load_design(a.b, a.top)
    r = verify(x, y, a.conflicts, a.bmc)
    print(f"{r.status} via {r.method}" + (f" -- {r.reason}" if r.reason else ""))
    if r.counterexample:
        print("counterexample:", dict(list(r.counterexample.items())[:24]))
    return 0 if r.status == "EQUIVALENT" else 1


def cmd_flow(a):
    sdc = Path(a.sdc).read_text() if a.sdc else None
    lib = _lib(a)
    power = _power_options(a)
    batch_b = _physical_options(a)
    if Path(a.input).suffix in (".v", ".sv"):          # RTL: multi-start over alternative arithmetic formulations
        top = a.top or Path(a.input).stem
        r = run_flow_rtl(Path(a.input).read_text(), top, lib, effort=a.effort, objective=a.objective,
                         period=a.period, sdc_text=sdc, jobs=getattr(a, "jobs", 1), fast=getattr(a, "fast", False),
                         target_period=getattr(a, "target_period", None), wire_model=getattr(a, "wire_model", "flat"), power_options=power, **batch_b)
        if getattr(a, "lec", False):
            from evohdl.eda.lec import yosys_lec
            st, _log = yosys_lec([str(Path(a.input).resolve())], top, r["netlist"], r.get("output_library", lib))
            print(f"yosys-equiv LEC: {st}")
            if st == "NOT_EQUIVALENT":
                raise SystemExit(2)
    else:
        g = load_design(a.input, a.top)
        r = run_flow(g, lib, a.top or Path(a.input).stem, a.effort, a.objective, a.period, sdc, power_options=power, **batch_b)
    print(format_table([r]))
    print(format_report(r["sta"]))
    if a.out:
        if "scan" in r:
            from evohdl.eda.lec import bus_verilog
            Path(a.out).write_text(bus_verilog(r["netlist"], r.get("output_library", lib)))
        else:
            Path(a.out).write_text(r["netlist"].to_verilog(r.get("output_library", lib)))
        print("wrote", a.out)
    physical = _physical_report(r, a.out)
    if physical:
        print(json.dumps(physical))
    if power is not None:
        print(json.dumps(r["power_optimization"]))
    return 0 if r["verified"] != "NOT_EQUIVALENT" else 1


PPA_MODES = {"area": ("area", 0.0), "balanced": ("delay", 0.15), "delay": ("delay", 0.0)}


def _power_arguments(parser):
    parser.add_argument("--clock-gating", action="store_true", help="gate clocks for feedback-enabled banks of at least four bits")
    parser.add_argument("--mbff", action="store_true", help="merge compatible registers using characterized 2-bit or 4-bit cells")
    parser.add_argument("--multi-vt", action="store_true", help="recover leakage with characterized HVT variants and native setup STA")
    parser.add_argument("--v2-power-opt", action="store_true", help="enable all Batch A power passes")
    parser.add_argument("--mbff-benchmark-macros", action="store_true", help="allow structural banks of discrete flops for MBFF benchmarking")


def _power_options(a):
    from evohdl.eda.power_opt import PowerOptions
    all_passes = getattr(a, "v2_power_opt", False)
    macros = getattr(a, "mbff_benchmark_macros", False)
    options = PowerOptions(all_passes or getattr(a, "clock_gating", False),
                           all_passes or getattr(a, "mbff", False) or macros,
                           all_passes or getattr(a, "multi_vt", False), macros)
    return options if any((options.clock_gating, options.mbff, options.multi_vt)) else None


def _physical_arguments(parser, *, transforms=True):
    parser.add_argument("--def", dest="floorplan", help="DEF floorplan for HPWL/parasitic estimates")
    parser.add_argument("--spef", help="routed distributed-net SPEF for static timing")
    if transforms:
        parser.add_argument("--retime", action="store_true", help="opt in to reset-preserving native register retiming")
        parser.add_argument("--insert-scan", action="store_true", help="insert scan-method compatible flip-flops and chains")
        parser.add_argument("--scan-chains", type=int, default=1, help="number of balanced chains with --insert-scan")


def _physical_options(a):
    scan = getattr(a, "insert_scan", False)
    count = getattr(a, "scan_chains", 1)
    if scan and count < 1:
        raise SystemExit("--scan-chains must be positive")
    return {"retiming": getattr(a, "retime", False), "floorplan": getattr(a, "floorplan", None),
            "spef": getattr(a, "spef", None), "scan_chains": count if scan else 0}


def _physical_report(result, path):
    out = {key: result[key] for key in ("retiming", "physical_timing") if key in result}
    scan = result.get("scan")
    if scan:
        from evohdl.eda.dft_scan import write_scan_metadata
        write_scan_metadata(Path(path).parent if path else Path.cwd(), scan)
        out["scan"] = {"chains": len(scan["chains"]), "scan_bits": scan["scan_bits"],
                       "unscanned": len(scan["unscanned"]), "functional_mode": scan["functional_mode"]}
    return out


def cmd_synth(a):
    from evohdl.eda.lec import bus_verilog, yosys_lec
    import os
    if getattr(a, "ppa_mode", None):                        # area: min area | balanced: delay-optimal cover relaxed by 15 % (Pareto) | delay: fastest
        a.objective, slack = PPA_MODES[a.ppa_mode]
        os.environ["EVOHDL_DELAY_SLACK"] = str(slack)
        os.environ["EVOHDL_PARETO_K"] = "6" if a.objective == "delay" else "0"     # per-node Pareto DP for the timing modes
    lib = _lib(a)
    rtl = Path(a.rtl)
    r = run_flow_rtl(rtl.read_text(), a.top, lib, objective=a.objective, period=a.period, sdc_text=Path(a.sdc).read_text() if a.sdc else None,
                     jobs=a.jobs, fast=a.fast, target_period=a.target_period, wire_model=a.wire_model,
                     power_options=_power_options(a), **_physical_options(a))
    nl = r["netlist"]
    lib = r.get("output_library", lib)
    status = r["verified"]
    rep = {"top": a.top, "cells": r["cells"], "area_um2": r["area"], "min_period_ns": r["min_period"], "verified_internal": status,
           "seconds": r["seconds"], "winning_start": r.get("winning_start")}
    if a.lec:
        rep["verified_yosys_equiv"] = yosys_lec([str(rtl.resolve())], a.top, nl, lib)[0]
    if "power_optimization" in r:
        rep.update(power_optimization=r["power_optimization"], power=r["power"], wns_ns=r["wns"])
    rep.update(_physical_report(r, a.out))
    try:
        text = bus_verilog(nl, lib)                         # bus ports a[7:0] preserved -> drop-in for hierarchical P&R scripts
    except Exception:                                       # noqa: sequential netlists keep the flat writer
        text = nl.to_verilog(lib)
    Path(a.out).write_text(text)
    if a.report:
        Path(a.report).write_text(json.dumps(rep, indent=1))
    print(json.dumps(rep))
    bad = status == "NOT_EQUIVALENT" or rep.get("verified_yosys_equiv") == "NOT_EQUIVALENT"
    return 1 if bad else 0


def _run_set(names, a, lib):
    rows = []
    for n in names:
        rows.append(run_flow(BENCHMARKS[n].build(), lib, n, a.effort, a.objective, a.period))
    return rows


def cmd_bench(a):
    if a.action == "list":
        for b in BENCHMARKS.values():
            print(f"{b.name:<18}{b.family:<16}{b.note}")
        return 0
    if a.action == "run-dir":
        lib = _lib(a)
        rows = []
        for f in sorted(Path(a.target).glob("*")):
            if f.suffix in (".bench", ".aag"):
                rows.append(run_flow(load_design(str(f)), lib, f.stem, a.effort, a.objective, a.period))
        print(format_table(rows) if rows else f"no .bench/.aag files in {a.target}")
        return 0
    names = list(BENCHMARKS) if a.target in (None, "all") else [a.target]
    rows = _run_set(names, a, _lib(a))
    print(format_table(rows))
    return 1 if any(r["verified"] == "NOT_EQUIVALENT" for r in rows) else 0


def cmd_regress(a):
    lib = _lib(a)
    rows = _run_set(list(BENCHMARKS), a, lib)
    con = connect(a.db)
    bad = find_regressions(con, rows, a.objective, a.effort, a.tolerance)
    print(format_table(rows))
    if not a.no_record:
        record(con, rows, a.objective, a.effort)
        print(f"\nrecorded {len(rows)} runs in {a.db}")
    if bad:
        print("\nREGRESSIONS:\n  " + "\n  ".join(bad))
        return 1
    print("\nno regressions vs previous run")
    return 0


def cmd_compare(a):
    from evohdl.eda.compare import run_suite
    import time
    out = Path(a.out_dir) if a.out_dir else REPO_ROOT / "benchmarks" / "reports" / time.strftime("%Y%m%d-%H%M%S")
    res = run_suite(Path(a.suite), a.lib, out, a.target, a.flavor or None, a.yosys_bin, a.effort, a.dont_use, a.only,
                    command="python -m evohdl.eda compare " + " ".join(sys.argv[2:]),
                    native_lib_max_mb=a.native_lib_max_mb)
    print(f"report: {res['report']}")
    for fl, s in res["summary"].items():
        gm = s["geomean_area_ratio"]
        print(f"[{fl}] compared {s['compared']}  geomean area ratio {'n/a' if gm is None else f'{gm:.4f}'}  "
              f"wins {len(s['wins'])}  ties {len(s['ties'])}  losses {len(s['losses'])}")
    return 0


def cmd_export(a):
    from evohdl.eda.netlist_read import read_verilog_netlist
    from evohdl.eda.openroad_bridge import export_bundle
    rtl = Path(a.rtl).read_text(encoding="utf-8")
    lib = _lib(a)
    if a.mapped_netlist:
        if a.v2_power_opt or a.clock_gating or a.mbff or a.multi_vt or a.retime or a.insert_scan:
            raise SystemExit("apply synthesis passes before importing a mapped handoff")
        nl = read_verilog_netlist(Path(a.mapped_netlist).read_text(encoding="utf-8"), lib, top=a.top)
        scan = None
    else:
        opts = _physical_options(a)
        r = run_flow_rtl(rtl, a.top, lib, period=a.period, fast=a.fast, power_options=_power_options(a), **opts)
        if r["verified"] != "EQUIVALENT":
            raise SystemExit(f"handoff logic equivalence returned {r['verified']}")
        nl, lib, scan = r["netlist"], r.get("output_library", lib), r.get("scan")
    sdc = Path(a.sdc).read_text(encoding="utf-8") if a.sdc else None
    print(json.dumps(export_bundle(a.openroad, nl, lib, rtl, a.period, sdc=sdc, floorplan=a.floorplan,
                                   scan=scan, liberty=a.lib)))
    return 0


def cmd_run(a):
    from evohdl.eda.openroad_bridge import run_bundle
    result = run_bundle(a.bundle, a.pdk_root, container=a.container, timeout=a.timeout, route_dir=a.route_dir,
                        post_route=a.post_route, checkpoint=a.router_checkpoint, resume_state=a.resume_state,
                        drt_threads=a.drt_threads, lvs_deck=a.lvs_deck)
    print(json.dumps(result))
    return int(result.get("status", "PASS") != "PASS")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m evohdl.eda", description="Native logic-level EDA kernel (no external tools).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, io=True):
        if io:
            p.add_argument("input")
        p.add_argument("--top")
        p.add_argument("--lib", default=str(DEFAULT_LIB))
        p.add_argument("--effort", type=int, default=2)
        p.add_argument("--fast", action="store_true", help="speed profile: ~2x faster on large designs, may cost up to a few %% area")
        p.add_argument("--wire-model", choices=["flat", "none", "liberty"], default="flat", help="STA wire cap: flat 1.5fF/fanout (default), none, or the Liberty wire_load table")
        p.add_argument("--target-period", type=float, default=None, help="delay objective: smallest-area netlist meeting this period (ns)")
        p.add_argument("--lec", action="store_true", help="also prove the netlist equal to the RTL with Yosys equiv (independent engine; combinational RTL only)")
        p.add_argument("--jobs", type=int, default=1, help="process-parallel start structures (identical result to --jobs 1)")
        p.add_argument("--objective", choices=["area", "delay"], default="area")
        p.add_argument("--period", type=float, default=2.0)
        p.add_argument("--sdc")
        p.add_argument("--out")

    for name, fn, h in (("elab", cmd_elab, "elaborate Verilog -> AIG (.aag/.bench out)"), ("opt", cmd_opt, "optimize + prove equivalent"),
                        ("map", cmd_map, "technology-map to a Liberty library"), ("sta", cmd_sta, "map, then STA + power"),
                        ("flow", cmd_flow, "optimize, map, verify, STA, power")):
        p = sub.add_parser(name, help=h)
        common(p)
        if name == "flow":
            _power_arguments(p)
            _physical_arguments(p)
        elif name == "sta":
            _physical_arguments(p, transforms=False)
            p.add_argument("--mapped", action="store_true", help="read structural Verilog for routed timing")
        p.set_defaults(fn=fn)
    p = sub.add_parser("ask", help="natural-language constraints (English/Hinglish), e.g. 'close prime_alu32 within 4 ns and area under 1200 um2'")
    p.add_argument("request"); p.add_argument("--lib", default=str(DEFAULT_LIB)); p.add_argument("--top"); p.add_argument("--out"); p.add_argument("--jobs", type=int, default=1)
    p.set_defaults(fn=lambda a: __import__("evohdl.eda.synth_cmd", fromlist=["cmd_ask"]).cmd_ask(a, _lib(a)))
    p = sub.add_parser("synth", help="RTL -> gate netlist with real bus ports + JSON report (drop-in for P&R flows such as OpenLane)")
    p.add_argument("rtl"); p.add_argument("--top", required=True); p.add_argument("--lib", default=str(DEFAULT_LIB)); p.add_argument("--out", required=True)
    p.add_argument("--report"); p.add_argument("--objective", choices=["area", "delay"], default="area"); p.add_argument("--period", type=float, default=5.0)
    p.add_argument("--target-period", type=float, default=None); p.add_argument("--sdc"); p.add_argument("--jobs", type=int, default=1); p.add_argument("--fast", action="store_true")
    p.add_argument("--wire-model", choices=["flat", "none", "liberty"], default="liberty"); p.add_argument("--lec", action="store_true")
    p.add_argument("--ppa-mode", choices=list(PPA_MODES), default=None, help="area | balanced (Pareto: delay-optimal cover with 15%% relaxed required time) | delay")
    _power_arguments(p)
    _physical_arguments(p)
    p.set_defaults(fn=cmd_synth)
    p = sub.add_parser("export", help="export a SKY130 OpenROAD handoff bundle")
    p.add_argument("rtl"); p.add_argument("--top", required=True); p.add_argument("--openroad", required=True)
    p.add_argument("--lib", required=True); p.add_argument("--mapped-netlist"); p.add_argument("--sdc")
    p.add_argument("--period", type=float, default=50.0); p.add_argument("--fast", action="store_true")
    _power_arguments(p)
    _physical_arguments(p)
    p.set_defaults(fn=cmd_export)
    p = sub.add_parser("run", help="run OpenROAD and KLayout from a prepared handoff bundle")
    p.add_argument("--flow", choices=["rtl2gds"], required=True)
    p.add_argument("--bundle", required=True); p.add_argument("--pdk-root", required=True)
    p.add_argument("--container", help="installed LibreLane tool image")
    p.add_argument("--route-dir", help="separate directory for physical tool artifacts")
    p.add_argument("--post-route", action="store_true", help="run SPEF feedback and LVS against an existing final route")
    p.add_argument("--lvs-deck", action="store_true", help="use the standalone SKY130 KLayout geometry-extraction deck for LVS")
    p.add_argument("--resume-state", help="original detailed routing state_in.json")
    p.add_argument("--router-checkpoint", help="saved detailed routing ODB")
    p.add_argument("--drt-threads", type=int, choices=(1, 2), default=2)
    p.add_argument("--timeout", type=float, default=10800)
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("cec", help="prove two designs equivalent")
    p.add_argument("a"), p.add_argument("b"), p.add_argument("--top")
    p.add_argument("--conflicts", type=int, default=200000), p.add_argument("--bmc", type=int, default=8)
    p.set_defaults(fn=cmd_cec)
    p = sub.add_parser("bench", help="list / run benchmarks")
    p.add_argument("action", choices=["list", "run", "run-dir"])
    p.add_argument("target", nargs="?")
    common(p, io=False)
    p.set_defaults(fn=cmd_bench)
    p = sub.add_parser("compare", help="head-to-head vs Yosys+ABC on a suite (needs Yosys for the baseline)")
    p.add_argument("--suite", default=str(REPO_ROOT / "benchmarks" / "suite.json"))
    p.add_argument("--lib", default=str(DEFAULT_LIB), help="Liberty file for the area comparison (use a REAL .lib!)")
    p.add_argument("--target", choices=["asic", "ice40"], default="asic")
    p.add_argument("--flavor", action="append", help="abc flavor(s); default: all")
    p.add_argument("--yosys-bin", default="yosys")
    p.add_argument("--effort", type=int, default=2)
    p.add_argument("--dont-use", action="append", help="cell pattern passed to abc -dont_use (repeatable)")
    p.add_argument("--only", nargs="*", help="run only these benchmark names")
    p.add_argument("--out-dir")
    p.add_argument("--native-lib-max-mb", type=float, default=8.0,
                   help="skip native Liberty parsing above this size (the pure-Python parser is slow on full PDK libs)")
    p.set_defaults(fn=cmd_compare)
    p = sub.add_parser("regress", help="run all benchmarks, store in the regression DB, flag regressions")
    common(p, io=False)
    p.add_argument("--db", default=str(DEFAULT_DB)), p.add_argument("--tolerance", type=float, default=0.02)
    p.add_argument("--no-record", action="store_true")
    p.set_defaults(fn=cmd_regress)
    a = ap.parse_args(argv)
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
