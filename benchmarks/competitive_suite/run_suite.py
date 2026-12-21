"""Run the public-design EvoHDL versus Yosys+ABC comparison on Linux."""

import argparse
import csv
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TAPEOUT = ROOT / "tapeout_picorv32"
sys.path.insert(0, str(TAPEOUT))
from synthesize import LIB, PERIOD, measure, monitor, synth, write_json
from benchmarks.industry_ppa_assets import sha256


def prepare_structural(args, design, lib, work):
    """Lower the largest structural EPFL RTL without running a generic optimization search."""
    from benchmarks.industry_ppa_netlist import CONE, boundaries, cut_design, expand_reference
    from benchmarks.run_industry_ppa import put_module, quote, read_module, yosys
    from verification.blif import read_blif

    args.timeout = max(args.timeout, 600)
    files = " ".join(quote(path) for path in design.files)
    yosys(args, work, "prepare", [f"read_verilog -sv {files}", f"hierarchy -check -top {design.top}",
                                  "proc -noopt", "flatten -noscopeinfo", "simplemap", "setundef -zero",
                                  "opt_clean", "check -assert", "write_json reference.json"])
    original = read_module(work / "reference.json", design.top)
    boundary = boundaries(original, lib)
    if boundary.state:
        raise ValueError("structural EPFL profile requires purely combinational RTL")
    cone, wrapper = cut_design(original, boundary)
    put_module(work / "wrapper.json", design.top, wrapper)
    put_module(work / "cone.json", CONE, cone)
    yosys(args, work, "cut", ["read_json cone.json", f"hierarchy -check -top {CONE}", "write_blif cone.blif"])
    reference = read_blif((work / "cone.blif").read_text(encoding="utf-8"))
    reference.inputs.sort(key=lambda port: int(port[0][1:]))
    return original, boundary, True, expand_reference(reference, cone, boundary)


def prepare_large_comb(args, design, lib, work):
    """Read the largest structural Verilog directly into a compact ABC AIG."""
    from benchmarks.industry_ppa_netlist import CONE, boundaries, cut_design, expand_reference
    from benchmarks.run_industry_ppa import put_module
    from verification.blif import read_blif, write_blif

    args.timeout = max(args.timeout, 600)
    shutil.copyfile(design.files[0], work / "original.v")
    (work / "lower.abc").write_text("read_verilog original.v\nstrash\nwrite_blif original.blif\n", encoding="utf-8")
    with (work / "lower.log").open("w", encoding="utf-8") as log:
        subprocess.run([args.abc, "-f", "lower.abc"], cwd=work, stdout=log, stderr=subprocess.STDOUT, check=True)
    reference = read_blif((work / "original.blif").read_text(encoding="utf-8"))
    if reference.latches:
        raise ValueError("the direct structural reader requires a combinational design")
    reference.inputs.sort()
    reference.outputs.sort()
    ports = {}
    for direction, signals in (("input", reference.inputs), ("output", reference.outputs)):
        for name, _ in signals:
            ports[name] = {"direction": direction, "bits": [len(ports) + 2]}
    original = {"ports": ports, "cells": {}, "netnames": {
        name: {"hide_name": 0, "bits": port["bits"]} for name, port in ports.items()}}
    boundary = boundaries(original, lib)
    cone, wrapper = cut_design(original, boundary)
    reference.inputs = [(f"i{i}", lit) for i, (_, lit) in enumerate(reference.inputs)]
    reference.outputs = [(f"o{i}", lit) for i, (_, lit) in enumerate(reference.outputs)]
    put_module(work / "wrapper.json", design.top, wrapper)
    (work / "cone.blif").write_text(write_blif(reference, CONE), encoding="utf-8")
    return original, boundary, True, expand_reference(reference, cone, boundary)


def direct_abc(work, _lib, *, fast=False):
    """Run Yosys 0.71's default Liberty mapping recipe from its exported BLIF."""
    binary = shutil.which("yosys-abc") or shutil.which("abc")
    recipe = (["strash", "dretime", "map"] if fast else
              ["strash", "&get -n", "&fraig -x", "&put", "scorr", "dc2", "dretime", "strash",
               "&get -n", "&dch -f", "&nf", "&put"])
    commands = ["read_blif cone.blif", "read_lib -w ../corner.lib", *recipe, "write_verilog abc_liberty-cone.v"]
    script = work / "abc_direct.script"
    mapped = work / "abc_liberty-cone.v"
    mapped.unlink(missing_ok=True)
    script.write_text("\n".join(commands) + "\n", encoding="utf-8")
    with (work / "abc_direct.log").open("w", encoding="utf-8") as log:
        subprocess.run([binary, "-f", script.name], cwd=work, stdout=log, stderr=subprocess.STDOUT, check=True)
    if not mapped.is_file():
        raise RuntimeError("ABC failed to emit a Verilog cone, see abc_direct.log")

EPFL = ("adder", "bar", "div", "hyp", "log2", "max", "multiplier", "sin", "sqrt", "square",
        "arbiter", "cavlc", "ctrl", "dec", "i2c", "int2float", "mem_ctrl", "priority", "router", "voter")
PICO_REV = "ef203c2b0a3fb793280f5114941416c425c5b461"
SERV_REV = "f200eb2ed7b69ac1c6b8eddd47654522aeee5ce8"
FEMTO_REV = "f5ada24ae6cca67d99889daec2c4ee44a6e59417"
EPFL_REV = "82d8cc6910419298e713a46644ed59fd3df53038"
FIELDS = ("suite", "design", "arm", "status", "cells", "area_um2", "critical_path_ns", "worst_slack_ns",
          "wns_ns", "power_mw", "wall_s", "cpu_s_sampled", "peak_rss_mb", "guest_min_available_mb",
          "lec", "state_cells", "proof_engine", "liberty_sha256", "scale_ands", "memory_limit_mib", "detail")


def download(url, path):
    if not path.exists():
        pending = path.with_suffix(path.suffix + ".part")
        subprocess.run(["curl", "-fsSL", "--retry", "3", "--max-time", "180", url, "-o", str(pending)], check=True)
        pending.replace(path)
    return path


def extract(source, target, accept):
    with tarfile.open(source) as archive:
        for member in archive:
            if member.isfile() and accept(member.name):
                dst = target / Path(member.name).name
                if not dst.exists():
                    with archive.extractfile(member) as data, dst.open("wb") as out:
                        shutil.copyfileobj(data, out)


def assets(work, sources=None):
    src = sources or work / "sources"
    epfl, serv, femto = (src / name for name in ("epfl", "serv", "femtorv"))
    for directory in (epfl, serv, femto):
        directory.mkdir(parents=True, exist_ok=True)
    for rtl in (ROOT / "benchmarks/epfl").glob("*.v"):
        shutil.copyfile(rtl, epfl / rtl.name)
    cache = Path.home() / ".cache/evohdl-benchmarks/EPFL_complete.tar.gz"
    if any(not (epfl / f"{name}.v").exists() for name in EPFL):
        source = cache if cache.exists() else download(f"https://codeload.github.com/lsils/benchmarks/tar.gz/{EPFL_REV}",
                                                        work / "epfl.tar.gz")
        # The official archive provides Verilog and, for some larger circuits, BLIF/AIG separately.
        extract(source, epfl, lambda name: Path(name).stem in EPFL and Path(name).suffix in (".v", ".blif"))
    if not (serv / "serv_rf_top.v").exists():
        source = download(f"https://codeload.github.com/olofk/serv/tar.gz/{SERV_REV}", work / "serv.tar.gz")
        extract(source, serv, lambda name: ("/rtl/" in name and name.endswith(".v")) or name.endswith("/LICENSE"))
    femto_rtl = download(f"https://raw.githubusercontent.com/BrunoLevy/learn-fpga/{FEMTO_REV}/FemtoRV/RTL/PROCESSOR/femtorv32_quark.v",
                         femto / "femtorv32_quark.v")
    pico = TAPEOUT / "rtl/picorv32.v"
    if not pico.exists():
        raise ValueError("fetch PicoRV32 with tapeout_picorv32/bootstrap.sh")

    sources = []
    for name in EPFL:
        path = epfl / f"{name}.v"
        if not path.exists():
            path = epfl / f"{name}.blif"
        top = "top"
        if path.exists():
            pattern = r"^\s*module\s+(\w+)\b" if path.suffix == ".v" else r"^\s*\.model\s+(\S+)"
            modules = re.findall(pattern, path.read_text(encoding="utf-8"), re.MULTILINE)
            if len(modules) == 1:
                top = modules[0]
        sources.append(("epfl", name, top, "", [path]))
    sources.extend([("riscv", "picorv32", "picorv32", "clk", [pico]),
                    ("riscv", "serv", "serv_rf_top", "clk", sorted(serv.glob("*.v"))),
                    ("riscv", "femtorv_quark", "FemtoRV32", "clk", [femto_rtl])])
    evidence = {}
    for _, name, top, clock, files in sources:
        evidence[name] = {"top": top, "clock": clock, "sources": {
            f.name: hashlib.sha256(f.read_bytes()).hexdigest() if f.exists() else None for f in files}}
    archive_hash = sha256(cache) if cache.exists() else None
    manifest = HERE / "source_manifest.json" if work == HERE / ".work" else work / "source_manifest.json"
    write_json(manifest, {"pico_revision": PICO_REV, "serv_revision": SERV_REV,
               "femto_revision": FEMTO_REV, "epfl_git_revision_for_download": EPFL_REV,
               "epfl_archive_sha256": archive_hash,
               "designs": evidence})
    return sources


def run_designs(work, selected, resume, scratch, abc_blif, abc_fast, source_cache=None, time_limit=None,
                selected_arm=None):
    designs = assets(work, source_cache)
    if selected:
        by_name = {design[1]: design for design in designs}
        designs = [by_name[name] for name in dict.fromkeys(selected)]
    for suite, name, top, clock, sources in designs:
        compact = suite == "epfl" and name == "hyp" and sources[0].suffix == ".v"
        arms = ("evohdl", "abc_liberty") if compact else ("abc_liberty", "evohdl")
        if selected_arm:
            arms = (selected_arm,)
        for arm in (("abc_liberty",) if abc_fast else arms):
            recorded_arm = "abc_fast" if abc_fast else arm
            case = work / name / recorded_arm
            case.mkdir(parents=True, exist_ok=True)
            previous = case / "result.json"
            if resume and previous.exists():
                prior = json.loads(previous.read_text(encoding="utf-8"))
                if (prior.get("status") == "PASS" and prior.get("lec") == "PASS"
                        and prior.get("power_mw") is not None and prior.get("wns_ns") is not None):
                    continue
            print(f"{name} {recorded_arm}", flush=True)
            execution = scratch / name / recorded_arm if scratch else case
            execution.mkdir(parents=True, exist_ok=True)
            data = execution / "synthesis.json"
            data.unlink(missing_ok=True)
            structural = suite == "epfl" and name == "div" and sources[0].suffix == ".v"
            direct = (abc_blif or abc_fast or compact) and arm == "abc_liberty"
            flags = (["--structural"] if structural else []) + (["--abc-blif"] if direct else [])
            if compact:
                flags.append("--compact-frontend")
            if abc_fast:
                flags.append("--abc-fast")
            if time_limit is not None:
                flags.extend(("--tool-timeout", str(max(1, time_limit - 120))))
            command = [sys.executable, str(Path(__file__).resolve()), "--worker", arm,
                       "--top", top, "--clock", clock, *flags, *map(str, sources)]
            deadline = time_limit if time_limit is not None else (900 if structural or compact else 660)
            result = monitor(command, execution, "synthesis", timeout=deadline, child_stack=64)
            if execution != case:
                for pattern in ("synthesis.monitor.log", "synthesis.json", "tuning.json", "*-proof.json", "*-sta.monitor.log", "abc_direct.log"):
                    for log in execution.glob(pattern):
                        shutil.copyfile(log, case / log.name)
            if data.exists():
                result.update(json.loads(data.read_text(encoding="utf-8")))
            result["lec"] = {"EQUIVALENT": "PASS", "NOT_EQUIVALENT": "FAIL"}.get(result.get("lec"), "UNKNOWN")
            result.update({"suite": suite, "design": name, "arm": recorded_arm, "memory_limit_mib": 2600})
            result["detail"] = os.path.relpath(case / "synthesis.monitor.log", HERE)
            if time_limit is not None:
                result["detail"] += f" | {time_limit}s worker limit"
            if abc_fast:
                result["detail"] += " | Yosys fast Liberty recipe on the exported cone BLIF"
            elif direct:
                result["detail"] += " | Default ABC recipe on the exported cone BLIF"
            if compact:
                result["detail"] += " | Shared direct structural Verilog reader"
            if result.get("sta_error"):
                result["detail"] += f" | {result['sta_error']}"
            if result["status"] != "PASS":
                log = (case / "synthesis.monitor.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()
                if log:
                    result["detail"] += f" | {log[-1][-240:]}"
                    if result["status"] == "ERROR" and re.search(r"\btimed out after \d", log[-1]):
                        result["status"] = "TIMEOUT"
            write_json(case / "result.json", result)
            write_results(work)


def write_results(work):
    rows = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(work.glob("*/*/result.json"))]
    for row in rows:
        if row.get("wns_ns") is None and row.get("worst_slack_ns") is not None:
            row["wns_ns"] = min(0, row["worst_slack_ns"])
        if row.get("suite") == "scale" and row.get("arm") == "flat_abc" and row.get("status") == "PASS":
            log = (HERE / row["detail"]).read_text(encoding="utf-8", errors="replace")
            cells = re.findall(r"^ABC RESULTS:\s+sky130_\S+ cells:\s+(\d+)", log, re.M)
            areas = re.findall(r"Chip area (?:in|for) module .*?:\s+([\d.eE+-]+)", log)
            if cells:
                row["cells"] = sum(map(int, cells))
            if areas:
                row["area_um2"] = float(areas[-1])
    path = (HERE if work == HERE / ".work" else work) / "results.csv"
    with tempfile.NamedTemporaryFile(mode="w", newline="", encoding="utf-8", dir=path.parent, delete=False) as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    Path(stream.name).replace(path)


def replay_sta(work, scratch, archive):
    from benchmarks.industry_ppa_assets import Design

    manifest = json.loads((HERE / "source_manifest.json").read_text(encoding="utf-8"))["designs"]
    for path in sorted(work.glob("*/*/result.json")):
        row = json.loads(path.read_text(encoding="utf-8"))
        if row.get("lec") != "PASS" or row.get("status") != "PASS" or row["suite"] == "scale":
            continue
        if row.get("power_mw") is not None and row.get("critical_path_ns") is not None:
            continue
        name, arm = row["design"], row["arm"]
        source = path.with_name(f"{arm}.v")
        if not source.exists():
            source = archive / name / arm / source.name
        if not source.exists() or sha256(source) != row.get("netlist_sha256"):
            continue
        print(f"OpenSTA {name} {arm}", flush=True)
        case = scratch / "sta" / name / arm
        case.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, case / source.name)
        info = manifest[name]
        design = Design(name, row["suite"], info["top"], (), (info["clock"],) if info["clock"] else ())
        try:
            row.update(measure(case, arm, design, PERIOD))
        except RuntimeError as error:
            print(str(error), flush=True)
            continue
        log = case / f"{arm}-sta.monitor.log"
        shutil.copyfile(log, path.with_name(log.name))
        row.pop("sta_error", None)
        row["detail"] = f".work/{name}/{arm}/synthesis.monitor.log | OpenSTA replayed from the proved netlist"
        write_json(path, row)
    write_results(work)


def compact_mapping_metrics(work, arm):
    from benchmarks.industry_ppa_assets import Design
    from benchmarks.industry_ppa_netlist import CONE
    from evohdl.eda.liberty import load_liberty

    flavor = arm + "-cone"
    mapped = work / f"{flavor}.v"
    lib = load_liberty(LIB)
    cells = [hit[1] for line in mapped.read_text(encoding="utf-8").splitlines()
             if (hit := re.match(r"^\s*(sky130_fd_sc_hd__\w+)\s+", line))]
    if not cells:
        raise ValueError("the mapped Verilog contains no SKY130 standard cells")
    metrics = {"cells": len(cells), "area_um2": round(sum(lib.cells[name].area for name in cells), 6),
               "state_cells": 0, "liberty_sha256": sha256(LIB), "netlist_sha256": sha256(mapped)}
    write_json(work / "recovered-metrics.json", metrics)
    try:
        metrics.update(measure(work, flavor, Design("hyp", "epfl", CONE, ()), PERIOD))
    except (RuntimeError, FileNotFoundError) as error:
        metrics["sta_error"] = str(error)
    write_json(work / "recovered-metrics.json", metrics)
    return metrics


def verify_compact_mapping(work, arm):
    mapped = work / f"{arm}-cone.v"
    recovered = work / "recovered.blif"
    recovered.unlink(missing_ok=True)
    ops = ["read_lib -w ../corner.lib", f"read_verilog -m {mapped.name}", "write_blif recovered.blif",
           "strash", "write_aiger mapped.aig", "read_blif cone.blif", "strash", "write_aiger reference.aig"]
    (work / "recover.abc").write_text("\n".join(ops) + "\n", encoding="utf-8")
    log = work / "recover-abc.log"
    binary = shutil.which("yosys-abc") or shutil.which("abc")
    with log.open("w", encoding="utf-8") as out:
        subprocess.run([binary, "-f", "recover.abc"], cwd=work, stdout=out, stderr=subprocess.STDOUT, check=True)
        if compact_ports(recovered) != compact_ports(work / "cone.blif"):
            raise ValueError("mapped Verilog changed the order of the AIG terminals")
        subprocess.run([binary, "-c", "&cec -T 420 reference.aig mapped.aig"], cwd=work, stdout=out,
                       stderr=subprocess.STDOUT, check=True)
    output = log.read_text(encoding="utf-8", errors="replace")
    if not recovered.is_file() or "Networks are equivalent" not in output:
        raise RuntimeError("ABC did not prove the mapped Verilog equivalent, see recover-abc.log")
    metrics = compact_mapping_metrics(work, arm)
    metrics.update(lec="PASS", proof_engine="abc-mapped-verilog")
    write_json(work / "recovered-metrics.json", metrics)
    return 0


def compact_ports(blif):
    pins = {}
    pending = ""
    with blif.open(encoding="utf-8") as stream:
        for line in stream:
            pending += line.strip()
            if pending.endswith("\\"):
                pending = pending[:-1] + " "
                continue
            words = pending.split()
            pending = ""
            if not words:
                continue
            if words[0] in (".inputs", ".outputs"):
                pins[words[0]] = words[1:]
                if len(pins) == 2:
                    return pins
    raise ValueError(f"missing BLIF terminals in {blif.name}")


def recover_hyp(work, scratch, metrics_only=False, abc_fast=False):
    for arm in (("abc_fast",) if abc_fast else ("evohdl", "abc_liberty")):
        flavor = "abc_liberty" if arm == "abc_fast" else arm
        case = work / "hyp" / arm
        result_path = case / "result.json"
        if not result_path.is_file():
            continue
        previous = json.loads(result_path.read_text(encoding="utf-8"))
        execution = scratch / "hyp" / arm
        if previous.get("lec") == "PASS" or not (execution / f"{flavor}-cone.v").exists():
            continue
        print(f"{'Measuring' if metrics_only else 'Verifying'} mapped hyp {arm}", flush=True)
        command = [sys.executable, str(Path(__file__).resolve()), "--recover-worker", flavor]
        if metrics_only:
            command.append("--metrics-only")
        (execution / "recovered-metrics.json").unlink(missing_ok=True)
        result = monitor(command, execution,
                         "recover", timeout=580, child_stack=64)
        for filename in ("recover.monitor.log", "recover-abc.log", f"{flavor}-cone-sta.monitor.log"):
            if (execution / filename).exists():
                shutil.copyfile(execution / filename, case / filename)
        measured = execution / "recovered-metrics.json"
        if not measured.exists():
            continue
        metrics = json.loads(measured.read_text(encoding="utf-8"))
        if metrics.get("lec") == "PASS":
            previous.update(status="PASS", wall_s=round(previous["wall_s"] + result["wall_s"], 3),
                            peak_rss_mb=max(previous["peak_rss_mb"], result["peak_rss_mb"]),
                            detail=f"{os.path.relpath(case / 'recover-abc.log', HERE)} | Mapped Verilog checkpoint replay")
        else:
            note = " | Recovered netlist metrics with inconclusive proof"
            if note not in previous["detail"]:
                previous["detail"] += note
        previous.update(metrics)
        write_json(result_path, previous)
        write_results(work)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", nargs="*", choices=(*EPFL, "picorv32", "serv", "femtorv_quark"))
    parser.add_argument("--arm", choices=("evohdl", "abc_liberty"), help="Run one arm of the default comparison")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--work-dir", type=Path, help="Write a fresh run and CSV to a separate work directory")
    parser.add_argument("--scratch-dir", type=Path, help="Optional disk location for generated machine files")
    parser.add_argument("--time-limit", type=int, help="Override the worker wall-time limit in seconds")
    parser.add_argument("--abc-blif", action="store_true", help="Run the default ABC recipe on the already-exported cone BLIF")
    parser.add_argument("--abc-fast", action="store_true", help="Record an additional run of Yosys's fast ABC Liberty recipe")
    parser.add_argument("--cached-sta", action="store_true", help="Use OpenSTA from the already installed LibreLane tool image")
    parser.add_argument("--sta-replay", type=Path, metavar="ARCHIVE", help="Fill timing and power from existing verified netlists")
    parser.add_argument("--recover-hyp", action="store_true", help="Verify saved hyp gate-level netlists from --scratch-dir")
    parser.add_argument("--metrics-only", action="store_true", help="Measure recovered hyp netlist PPA while retaining the recorded proof status")
    parser.add_argument("--recover-worker", choices=("evohdl", "abc_liberty"), help=argparse.SUPPRESS)
    parser.add_argument("--worker", choices=("evohdl", "abc_liberty"), help=argparse.SUPPRESS)
    parser.add_argument("--top", help=argparse.SUPPRESS)
    parser.add_argument("--clock", help=argparse.SUPPRESS)
    parser.add_argument("--structural", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--compact-frontend", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--tool-timeout", type=int, default=540, help=argparse.SUPPRESS)
    parser.add_argument("sources", type=Path, nargs="*")
    args = parser.parse_args()
    if args.time_limit is not None and args.time_limit <= 0:
        parser.error("--time-limit must be positive")
    if args.arm and args.abc_fast:
        parser.error("--abc-fast already selects the additional ABC arm")
    if args.recover_worker:
        if args.metrics_only:
            compact_mapping_metrics(Path.cwd(), args.recover_worker)
            return 0
        return verify_compact_mapping(Path.cwd(), args.recover_worker)
    if args.worker:
        from tune import optimize
        flags = {"prepare_design": prepare_structural} if args.structural else {}
        if args.compact_frontend:
            flags["prepare_design"] = prepare_large_comb
        mapper = None
        if args.worker == "evohdl":
            mapper = optimize
        elif args.abc_blif:
            mapper = functools.partial(direct_abc, fast=args.abc_fast)
        result = synth(Path.cwd(), args.top, args.sources, args.clock, args.worker, mapper=mapper,
                       tool_timeout=args.tool_timeout, **flags)
        return int(result["lec"] != "EQUIVALENT")

    os.environ.update({"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1"})
    os.environ.setdefault("EVOHDL_NATIVE_LIB", str(TAPEOUT / ".work/native/evohdl_native.so"))
    if args.cached_sta:
        os.environ["PATH"] = str(HERE / "cached_tools") + os.pathsep + os.environ.get("PATH", "")
    default_work = HERE / ".work"
    work = args.work_dir.resolve() if args.work_dir else default_work
    work.mkdir(parents=True, exist_ok=True)
    scratch = args.scratch_dir.resolve() if args.scratch_dir else None
    if args.recover_hyp:
        if scratch is None:
            parser.error("--recover-hyp requires --scratch-dir")
        recover_hyp(work, scratch, args.metrics_only, args.abc_fast)
    elif args.sta_replay:
        replay_sta(work, scratch or work, args.sta_replay.resolve())
    else:
        cache = default_work / "sources"
        run_designs(work, args.only, args.resume, scratch, args.abc_blif, args.abc_fast,
                    cache if cache.is_dir() else None, args.time_limit, args.arm)
    return 0


if __name__ == "__main__":
    sys.exit(main())
