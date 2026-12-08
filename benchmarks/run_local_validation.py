#!/usr/bin/env python3
"""
run_local_validation.py -- reproducible local validation suite for a multi-core workstation (IISc demo / tape-out package).

    python benchmarks/run_local_validation.py --stages h2h scale openlane            # everything available on this machine
    python benchmarks/run_local_validation.py --stages h2h --libs sky130 gf180 asap7 --modes area balanced delay
    python benchmarks/run_local_validation.py --stages scale --jobs 1 8 16 --scale-ands 1000000 10000000
    python benchmarks/run_local_validation.py --dry-run                              # show what would run, create configs, skip tools

Stages
  h2h       Fresh Yosys+ABC (default + area_strong scripts, same Liberty, same cell set) vs EvoHDL in --ppa-mode area|balanced|delay on every
            benchmark in benchmarks/suite.json (incl. epfl_priority) and any `--extra name=top=file.v[,file2.v]` design (e.g. a real PicoRV32).
            Libraries: sky130 (libs/sky130_hd_usable.lib), gf180 / asap7 (libs/*_usable.lib; run `bash scripts/fetch_pdk_libs.sh` once, needs network).
            Every EvoHDL result is LEC-verified inside the flow; Yosys area is read from `stat -liberty`. Timing (STA min-period, C++ STA) is
            reported for EvoHDL only -- Yosys netlists are not re-timed here (use scripts/opensta_xcheck.py for an independent OpenSTA number).
  scale     scripts/bench_scale.py for each --scale-ands size x --jobs list in fresh processes: wall-clock speed-up, peak RSS, cells, formal
            cut-point LEC. Targets from the brief (<1.5 GB, <5 min) are checked and printed PASS/FAIL, never assumed.
  openlane  For each design: EvoHDL synth -> output_evohdl.v, then an OpenLane 2 config + state file that starts the flow AFTER synthesis
            (floorplan, placement, CTS, routing, STA, DRC, LVS, antenna) on the EvoHDL netlist. If `openlane` is on PATH it is run and
            `metrics.json` is parsed for DRC / LVS / setup-WNS; otherwise the configs are written and the exact command is printed.
            NOTE: the OpenLane hook is generated from the documented OpenLane 2 interface and could not be executed in the dev sandbox
            (no OpenLane/Docker there) -- treat the first local run as the validation of the hook itself.

Results: benchmarks/validation/<stage>_*.json and benchmarks/validation/SUMMARY.md.
"""
import argparse, json, os, shutil, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))
OUT = ROOT / "benchmarks" / "validation"
LIBS = {"sky130": ROOT / "libs" / "sky130_hd_usable.lib", "gf180": ROOT / "libs" / "gf180mcu_7t5v0_usable.lib",
        "asap7": ROOT / "libs" / "asap7_rvt_tt_usable.lib"}
MODES = {"area": ("area", 0.0), "balanced": ("delay", 0.15), "delay": ("delay", 0.0)}


def sh(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


# ------------------------------------------------------------------------------------------------------------ h2h
def stage_h2h(a, rows):
    from evohdl.eda.elaborate import elaborate_variants
    from evohdl.eda.flow import run_flow
    from evohdl.eda.liberty import load_liberty
    import h2h_direct
    suite = json.loads((ROOT / "benchmarks" / "suite.json").read_text())["benchmarks"]
    for spec in a.extra:                                                   # name=top=file.v[,file2.v]
        name, top, files = spec.split("=", 2)
        suite.append({"name": name, "top": top, "files": files.split(","), "sequential": False})
    have_yosys = shutil.which("yosys") is not None
    for lname in a.libs:
        lp = LIBS[lname]
        if not lp.exists():
            print(f"[h2h] {lname}: {lp.name} missing -> run `bash scripts/fetch_pdk_libs.sh` (network) first; skipped"); continue
        if a.dry_run:
            print(f"[h2h] would run {len(suite)} designs x modes {a.modes} on {lname}"); continue
        lib = load_liberty(str(lp))
        for b in suite:
            if a.only and b["name"] not in a.only:
                continue
            files = [str(ROOT / f) if not Path(f).is_absolute() else f for f in b["files"]]
            seq = bool(b.get("sequential"))
            row = {"lib": lname, "name": b["name"]}
            if have_yosys:
                for k, sc in (("yosys_default", None), ("yosys_area_strong", h2h_direct.AREA_STRONG)):
                    row[k], _ = h2h_direct.yosys_area(files, b["top"], str(lp.resolve()), sc, seq, a.timeout)
            else:
                row["yosys_default"] = row["yosys_area_strong"] = None
            src = "\n".join(Path(f).read_text() for f in files)
            for mode in a.modes:
                obj, slack = MODES[mode]
                os.environ["EVOHDL_DELAY_SLACK"] = str(slack)
                os.environ["EVOHDL_PARETO_K"] = "6" if obj == "delay" else "0"
                vs = elaborate_variants(src, b["top"], speed=(obj == "delay"))
                t = time.time()
                r = run_flow(vs[0], lib, b["top"], 2, obj, 5.0, alts=vs[1:], jobs=a.flow_jobs)
                row[mode] = {"area": r["area"], "cells": r["cells"], "min_period_ns": r["min_period"], "lec": r["verified"], "seconds": round(time.time() - t, 1)}
            best = min([v for v in (row["yosys_default"], row["yosys_area_strong"]) if v] or [0]) or None
            if best:
                row["area_vs_best_yosys_pct"] = round((row["area"]["area"] / best - 1) * 100, 2) if "area" in row else None
            rows.append(row)
            print(json.dumps(row), flush=True)
    if not have_yosys and not a.dry_run:
        print("[h2h] WARNING: `yosys` not on PATH -- EvoHDL columns only; install Yosys (+ABC) for the head-to-head")


# ------------------------------------------------------------------------------------------------------------ scale
def stage_scale(a, rows):
    for ands in a.scale_ands:
        for kind in a.scale_kinds:
            cmd = [sys.executable, str(ROOT / "scripts" / "bench_scale.py"), "--kind", kind, "--ands", str(ands), "--jobs", *map(str, a.jobs)]
            if a.dry_run:
                print("[scale] would run:", " ".join(cmd)); continue
            r = sh(cmd)
            res = json.loads((ROOT / "benchmarks" / "scale_results.json").read_text()) if r.returncode in (0, 1) else []
            for x in res:
                x.update(kind=kind, target_ram_ok=x["peak_rss_mb"] < 1500, target_time_ok=x["seconds"] < 300)
                rows.append(x)
            print(r.stdout[-1500:])


# ------------------------------------------------------------------------------------------------------------ openlane
def stage_openlane(a, rows):
    suite = json.loads((ROOT / "benchmarks" / "suite.json").read_text())["benchmarks"]
    names = a.ol_designs or ["add16", "mul8", "alu_basic"]
    ol = shutil.which("openlane")
    for b in suite:
        if b["name"] not in names:
            continue
        d = OUT / "openlane" / b["name"]; d.mkdir(parents=True, exist_ok=True)
        netlist = d / "output_evohdl.v"
        files = [str(ROOT / f) for f in b["files"]]
        cmd = [sys.executable, "-m", "evohdl.eda.cli", "synth", files[0], "--top", b["top"], "--out", str(netlist), "--ppa-mode", a.ol_mode,
               "--lib", str(LIBS["sky130"]), "--jobs", str(a.flow_jobs)]
        if not a.dry_run:
            r = sh(cmd, cwd=str(ROOT))
            if not netlist.exists():
                print(f"[openlane] {b['name']}: synth failed: {(r.stderr or r.stdout)[-300:]}"); continue
        cfg = {"DESIGN_NAME": b["top"], "VERILOG_FILES": [str(netlist)], "CLOCK_PORT": None, "CLOCK_PERIOD": 10.0,
               "FP_CORE_UTIL": 40, "PL_TARGET_DENSITY_PCT": 50, "RUN_CTS": True, "RUN_LVS": True, "RUN_DRC": True,
               "meta": {"version": 2, "flow": "Classic", "substituting_steps": {"Yosys.Synthesis": None}}}
        if not b.get("sequential"):
            cfg.pop("CLOCK_PORT"); cfg["RUN_CTS"] = False; cfg["CLOCK_PERIOD"] = 10.0
        (d / "config.json").write_text(json.dumps(cfg, indent=2))
        (d / "initial_state.json").write_text(json.dumps({"nl": str(netlist)}, indent=2))
        run_cmd = f"openlane --pdk sky130A --run-tag evohdl --with-initial-state {d / 'initial_state.json'} --from OpenROAD.Floorplan {d / 'config.json'}"
        row = {"design": b["name"], "netlist": str(netlist), "command": run_cmd, "ran": False}
        if ol and not a.dry_run:
            r = sh(run_cmd.split(), cwd=str(d)); row["ran"] = True; row["returncode"] = r.returncode
            mets = sorted(d.glob("runs/evohdl/final/metrics.json"))
            if mets:
                m = json.loads(mets[-1].read_text())
                row.update(drc=m.get("route__drc_errors"), lvs=m.get("design__lvs_error__count"), setup_wns=m.get("timing__setup__ws"),
                           hold_wns=m.get("timing__hold__ws"), antenna=m.get("antenna__violating__nets"),
                           clean=(m.get("route__drc_errors") == 0 and m.get("design__lvs_error__count") == 0))
        else:
            print(f"[openlane] {b['name']}: config written; run:\n    {run_cmd}")
        rows.append(row)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stages", nargs="+", default=["h2h", "scale", "openlane"], choices=["h2h", "scale", "openlane"])
    ap.add_argument("--libs", nargs="+", default=["sky130", "gf180", "asap7"], choices=list(LIBS))
    ap.add_argument("--modes", nargs="+", default=["area", "balanced", "delay"], choices=list(MODES))
    ap.add_argument("--only", nargs="*", help="restrict h2h to these benchmark names")
    ap.add_argument("--extra", nargs="*", default=[], help="name=top=file.v[,file2.v]  (e.g. picorv32=picorv32=/path/picorv32.v)")
    ap.add_argument("--jobs", type=int, nargs="+", default=[1, 8, 16])
    ap.add_argument("--flow-jobs", type=int, default=os.cpu_count() or 1)
    ap.add_argument("--scale-ands", type=int, nargs="+", default=[1_000_000, 10_000_000])
    ap.add_argument("--scale-kinds", nargs="+", default=["multiplier", "mac_farm"])
    ap.add_argument("--ol-designs", nargs="*"); ap.add_argument("--ol-mode", default="balanced", choices=list(MODES))
    ap.add_argument("--timeout", type=int, default=3600); ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    summary = [f"# EvoHDL local validation  ({time.strftime('%Y-%m-%d %H:%M')}, {os.cpu_count()} CPUs)\n"]
    for st, fn in (("h2h", stage_h2h), ("scale", stage_scale), ("openlane", stage_openlane)):
        if st not in a.stages:
            continue
        rows = []
        fn(a, rows)
        (OUT / f"{st}_results.json").write_text(json.dumps(rows, indent=1, default=str))
        summary.append(f"## {st}: {len(rows)} result rows -> benchmarks/validation/{st}_results.json\n")
        if st == "h2h" and rows:
            wins = [r for r in rows if r.get("area_vs_best_yosys_pct") is not None]
            if wins:
                v = [r["area_vs_best_yosys_pct"] for r in wins]
                summary.append(f"EvoHDL(area mode) vs best Yosys: mean {sum(v) / len(v):+.2f} %, better on {sum(x < 0 for x in v)}/{len(v)}\n")
    (OUT / "SUMMARY.md").write_text("\n".join(summary))
    print("\n".join(summary))


if __name__ == "__main__":
    main()
