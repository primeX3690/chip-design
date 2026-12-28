"""Export a physical handoff and run the repository's SKY130 OpenROAD flow."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from evohdl.eda.lec import bus_verilog
from evohdl.paths import REPO_ROOT


def _id(value):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", value):
        raise ValueError(f"unsupported physical design identifier {value!r}")
    return value


def export_bundle(out, nl, lib, source, period, sdc=None, floorplan=None, scan=None, liberty=None):
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    top = _id(nl.name)
    clock = _id(nl.clock) if nl.clock else None
    if not math.isfinite(period) or period <= 0:
        raise ValueError("clock period must be positive and finite")
    (out / "source.v").write_text(source, encoding="utf-8")
    gate = out / "synth_netlist.v"
    gate.write_text(bus_verilog(nl, lib), encoding="utf-8")
    if liberty:
        shutil.copyfile(liberty, out / "corner.lib")
    lines = ([sdc.rstrip()] if sdc else [f"create_clock -name core_clk -period {period:g}" +
                                        (f" [get_ports {{{clock}}}]" if clock else "")])
    protected = {}
    for cell in nl.cells:
        if not {"DONT_TOUCH", "NO_RETIME", "dont_touch", "no_retime"}.intersection(cell.attributes):
            continue
        if any(ch in cell.name for ch in "{}\r\n"):
            raise ValueError("protected instance name contains Tcl delimiters")
        protected[cell.name] = cell.type
        lines.append(f"if {{[llength [info commands set_dont_touch]]}} {{set_dont_touch [get_cells {{{cell.name}}}]}}")
    if scan:
        from evohdl.eda.dft_scan import write_scan_metadata
        write_scan_metadata(out, scan)
        lines.append("set_case_analysis 0 [get_ports {scan_enable}]")
        (out / "scan_mode.sdc").write_text(f"source {{{out / 'constraints.sdc'}}}\n"
                                          "unset_case_analysis [get_ports {scan_enable}]\n"
                                          "set_case_analysis 1 [get_ports {scan_enable}]\n", encoding="utf-8")
    (out / "constraints.sdc").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if floorplan:
        hints = Path(floorplan).read_text(encoding="utf-8")
    else:
        # An unplaced rectangular hint is portable. The backend snaps rows and
        # core boundaries to its technology grid during actual floorplanning.
        side = math.ceil(math.sqrt(max(nl.area(lib), 1) / 0.35) + 20) * 1000
        hints = f"VERSION 5.8 ;\nDIVIDERCHAR \"/\" ;\nBUSBITCHARS \"[]\" ;\nDESIGN {top} ;\n"
        hints += f"UNITS DISTANCE MICRONS 1000 ;\nDIEAREA ( 0 0 ) ( {side} {side} ) ;\nEND DESIGN\n"
    (out / "floorplan_hints.def").write_text(hints, encoding="utf-8")
    payload = {"top": top, "clock": clock, "period_ns": period, "import_def": bool(floorplan),
               "cells": len(nl.cells), "area_um2": nl.area(lib),
               "scan_bits": scan["scan_bits"] if scan else 0, "scan_chains": len(scan["chains"]) if scan else 0,
               "macros": sorted(getattr(nl, "macro_verilog", {})), "protected": protected,
               "netlist_sha256": hashlib.sha256(gate.read_bytes()).hexdigest()}
    (out / "handoff.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


def _run_logged(command, log, timeout):
    with log.open("w", encoding="utf-8") as out:
        subprocess.run(command, stdout=out, stderr=subprocess.STDOUT, check=True, timeout=timeout,
                       env={**os.environ, "OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "2",
                            "QT_QPA_PLATFORM": "offscreen", "EVOHDL_MAX_THREADS": "2"})


def _signoff_artifacts(run):
    final = run / "final"
    metrics_file = final / "metrics.json"
    if metrics_file.is_file():
        paths = {kind: sorted((final / kind).rglob(pattern)) for kind, pattern in
                 (("gds", "*.gds"), ("nl", "*.v"), ("odb", "*.odb"), ("spef", "*.spef"))}
        return json.loads(metrics_file.read_text()), paths
    # LibreLane saves this state before checking deferred flow errors.
    states = sorted(run.glob("*-misc-reportmanufacturability/state_out.json"))
    if not states:
        return None
    state = json.loads(states[-1].read_text())
    paths = {}
    for kind in ("gds", "nl", "odb", "spef"):
        view = state.get(kind)
        candidates = view.values() if isinstance(view, dict) else [view]
        paths[kind] = [Path(p) for p in candidates if isinstance(p, str) and Path(p).is_file()]
    return state["metrics"], paths


def _post_route_timing(wires, selected, bundle, data):
    from evohdl.eda import native
    from evohdl.eda.liberty import load_liberty
    from evohdl.eda.native_sta import analyze_native
    from evohdl.eda.phys_aware import read_timing_netlist, timing_inputs
    from evohdl.eda.sta import parse_sdc

    liberty = bundle / "corner.lib"
    if not liberty.is_file() or wires is None:
        return {"status": "routed netlist or Liberty unavailable"}
    try:
        lib = load_liberty(liberty)
        nl = read_timing_netlist(wires, data["top"], lib)
        emitted = {c.name: c.type for c in nl.cells}
        changed = [name for name, kind in data.get("protected", {}).items() if emitted.get(name) != kind]
        if changed:
            return {"status": "protected instances changed after routing", "instances": changed}
        nl.clock = data["clock"]
        cons = parse_sdc((bundle / "constraints.sdc").read_text(encoding="utf-8"), nl)
        parasitics, summary = timing_inputs(nl, lib, spef_path=selected)
        timing = analyze_native(nl, lib, cons, parasitics=parasitics)
        return {**summary, "status": "PASS", "wns_ns": timing.wns, "min_period_ns": timing.min_period}
    except (native.Unsupported, OSError, ValueError) as exc:
        return {"status": str(exc)}


def _reachable_cdl(reference, masters, top, *, spice_primitives=False):
    block = re.compile(r"^[ \t]*\.subckt[ \t]+(\S+)[^\n]*\n.*?^[ \t]*\.ends\b[^\n]*", re.I | re.M | re.S)
    definitions = {}
    for text in (masters, reference):
        definitions.update((item[1].casefold(), item[0]) for item in block.finditer(text))
    pending = [top.casefold()]
    selected = {}
    while pending:
        name = pending.pop()
        if name in selected:
            continue
        if name not in definitions:
            raise ValueError(f"missing CDL subcircuit {name}")
        selected[name] = definitions[name]
        joined = re.sub(r"\n[ \t]*\+[ \t]*", " ", selected[name])
        for call in re.finditer(r"^[ \t]*X\S+[^\n]*", joined, re.I | re.M):
            words = call[0].split()
            model_end = next((i for i, word in enumerate(words) if "=" in word or word.casefold() == "params:"), len(words))
            model = words[model_end - 1].casefold()
            if not (spice_primitives and model.startswith("sky130_fd_pr__")):
                pending.append(model)
    return "\n\n".join(selected.values()) + "\n"


def _run_measured(prefix, command, log, timeout):
    if prefix:
        # The outer time command sees the Docker client. Measure the tool in the container.
        measure = ("import resource, subprocess, sys\n"
                   "try:\n"
                   "    process = subprocess.run(sys.argv[2:], timeout=float(sys.argv[1]))\n"
                   "finally:\n"
                   "    print('Tool peak RSS (KiB):', resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)\n"
                   "sys.exit(process.returncode)\n")
        command = ["python3", "-c", measure, str(timeout), *command]
    _run_logged([*prefix, *command], log, timeout + 30 if prefix else timeout)


def _peak_rss(log_text):
    peak = re.search(r"Tool peak RSS \(KiB\): (\d+)", log_text)
    return int(peak[1]) if peak else None


def _write_reference(prefix, routed, masters, reference, script, log, timeout):
    for p in (routed, masters, reference):
        if any(ch in str(p) for ch in "{}\r\n"):
            raise ValueError("physical artifact path contains Tcl delimiters")
    script.write_text(f"read_db {{{routed}}}\nwrite_cdl -include_fillers -masters {{{masters}}} {{{reference}}}\nexit\n",
                      encoding="utf-8")
    _run_logged([*prefix, "openroad", "-exit", str(script)], log, timeout)


def _klayout_deck_lvs(prefix, routed, pdk_root, gds, bundle, top, timeout):
    masters = pdk_root / "sky130A/libs.ref/sky130_fd_sc_hd/cdl/sky130_fd_sc_hd.cdl"
    deck = pdk_root / "sky130A/libs.tech/klayout/lvs/sky130.lvs"
    if not masters.is_file() or not deck.is_file() or routed is None:
        return {"status": "missing routed database, cell CDL, or LVS deck"}
    reference = bundle / "reference.cdl"
    bridge = bundle / "extract_reference.tcl"
    db = bundle / "klayout.lvsdb"
    log = bundle / "klayout_lvs.log"
    reference_log = bundle / "reference_cdl.log"
    try:
        db.unlink(missing_ok=True)
        _write_reference(prefix, routed, masters, reference, bridge, reference_log, timeout)
        # The PDK CDL also contains unrelated macros. KLayout validates all calls in loaded definitions.
        text = _reachable_cdl(reference.read_text(encoding="utf-8"), masters.read_text(encoding="utf-8"), top)
        reference.write_text(text, encoding="utf-8")
    except (OSError, ValueError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        return {"status": "FAILED", "detail": str(exc), "log": str(reference_log)}
    command = ["klayout", "-b", "-r", str(deck), "-rd", f"input={gds}", "-rd", f"report={db}",
               "-rd", f"schematic={reference}", "-rd", f"target_netlist={bundle / 'klayout_extracted.cir'}",
               "-rd", "thr=2", "-rd", "run_mode=deep", "-rd", "schematic_simplify=true"]
    error = None
    try:
        _run_measured(prefix, command, log, timeout)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        error = str(exc)
    result = log.read_text(encoding="utf-8", errors="replace")
    passed = error is None and db.is_file() and bool(re.search(r"(?im)Congratulations! Netlists match\.[ \t]*$", result))
    mismatch = "Netlists don't match" in result
    return {"status": "PASS" if passed else "FAIL" if mismatch else "FAILED",
            "database": str(db) if db.is_file() else None, "log": str(log), "detail": error,
            "peak_rss_kib": _peak_rss(result), "extractor": "klayout"}


def _klayout_spice(text):
    def value(token):
        number = token.split("=", 1)[1].casefold()
        return float(number[:-1]) * 1e-6 if number.endswith("u") else float(number)

    def primitive(match):
        words = match[0].split()
        index = next((i for i, word in enumerate(words) if word.casefold().startswith("sky130_fd_pr__")), None)
        if index is None:
            return match[0]
        name, pins, model = words[0][1:], " ".join(words[1:index]), words[index].casefold()
        params = {word.split("=")[0].casefold(): value(word) for word in words[index + 1:] if "=" in word}
        if "fet_" in model:
            return f"M{name} {pins} {model} W={params['w']:.12g}u L={params['l']:.12g}u"
        if model == "sky130_fd_pr__res_generic_po":
            # The two netlists use the same sheet resistance, so L/W preserves the resistor comparison.
            return f"R{name} {pins} {params['l']/params['w']:.12g}"
        if model == "sky130_fd_pr__diode_pw2nd_05v5":
            return f"D{name} {pins} {model} AREA={params['area']:.12g}"
        raise ValueError(f"KLayout SPICE comparison does not support {model}")

    return re.sub(r"^[ \t]*[xX][^\n]+", primitive, text, flags=re.M)


def _klayout_gds_lvs(prefix, routed, pdk_root, gds, bundle, top, timeout):
    masters = pdk_root / "sky130A/libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice"
    magicrc = pdk_root / "sky130A/libs.tech/magic/sky130A.magicrc"
    if routed is None or not masters.is_file() or not magicrc.is_file():
        return {"status": "FAILED", "detail": "missing routed database, SKY130 SPICE, or Magic configuration"}
    extract_log = bundle / "lvs_extraction.log"
    reference_log = bundle / "reference_cdl.log"
    compare_log = bundle / "klayout_lvs.log"
    active_log = extract_log
    try:
        with TemporaryDirectory(prefix="evohdl-lvs-", dir=gds.parent) as directory:
            work = Path(directory)
            layout, reference = work / "layout.spice", work / "reference.spice"
            if any(ch in str(gds) for ch in "{}\r\n"):
                raise ValueError("GDS path contains Tcl delimiters")
            extract = work / "extract.tcl"
            extract.write_text(f"gds read {{{gds}}}\nload {{{top}}} -dereference\ncd {{{work}}}\n"
                               "extract do local\nextract no capacitance\nextract no coupling\n"
                               "extract no resistance\nextract no adjust\nextract unique\nextract\n"
                               f"ext2spice lvs\next2spice -o {{{layout}}} {{{top}.ext}}\nquit -noprompt\n",
                               encoding="utf-8")
            _run_measured(prefix, ["env", f"PDK_ROOT={pdk_root}", "magic", "-dnull", "-noconsole",
                                   "-rcfile", str(magicrc), str(extract)], extract_log, timeout)
            active_log = reference_log
            _write_reference(prefix, routed, masters, reference, work / "reference.tcl", reference_log, timeout)
            active_log = compare_log
            published_layout = bundle / "lvs_layout.spice"
            shutil.copyfile(layout, published_layout)
            layout.write_text(_klayout_spice(layout.read_text(encoding="utf-8")), encoding="utf-8")
            selected = _reachable_cdl(reference.read_text(encoding="utf-8"), masters.read_text(encoding="utf-8"),
                                      top, spice_primitives=True)
            reference.write_text(_klayout_spice(selected), encoding="utf-8")
            compare = work / "compare.py"
            compare.write_text("import pya\n\n"
                               "def read(path):\n"
                               "    result = pya.Netlist()\n"
                               "    result.read(path, pya.NetlistSpiceReader())\n"
                               "    result.simplify()\n"
                               "    return result\n\n"
                               "same = pya.NetlistComparer().compare(read(layout), read(schematic))\n"
                               "print('KLayout circuit comparison:', 'PASS' if same else 'FAIL')\n", encoding="utf-8")
            _run_measured(prefix, ["klayout", "-b", "-r", str(compare), "-rd", f"layout={layout}", "-rd",
                                   f"schematic={reference}"], compare_log, timeout)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        return {"status": "FAILED", "detail": str(exc), "log": str(active_log), "extractor": "magic"}
    result = compare_log.read_text(encoding="utf-8", errors="replace")
    verdict = re.search(r"(?m)^KLayout circuit comparison: (PASS|FAIL)[ \t]*$", result)
    return {"status": verdict[1] if verdict else "FAILED", "log": str(compare_log), "extractor": "magic",
            "layout_spice": str(published_layout), "peak_rss_kib": _peak_rss(result),
            "extraction_peak_rss_kib": _peak_rss(extract_log.read_text(encoding="utf-8", errors="replace"))}


def run_bundle(bundle, pdk_root, *, container=None, timeout=10800, memory_mib=1900, route_dir=None, post_route=False,
               checkpoint=None, resume_state=None, drt_threads=2, lvs_deck=False):
    bundle = Path(bundle).resolve()
    data = json.loads((bundle / "handoff.json").read_text())
    _id(data["top"])
    if data.get("netlist_sha256") and hashlib.sha256((bundle / "synth_netlist.v").read_bytes()).hexdigest() != data["netlist_sha256"]:
        raise ValueError("handoff netlist changed after export")
    if not data["clock"]:
        raise ValueError("SKY130 RTL-to-GDS flow requires a primary clock")
    if data["macros"]:
        raise ValueError("supply characterized physical cells for generated macros before routing")
    pdk_root = Path(pdk_root).resolve()
    run = Path(route_dir).resolve() if route_dir else bundle / "route"
    run.mkdir(parents=True, exist_ok=True)
    result_file = bundle / "rtl2gds.json"
    monitor = bundle / "physical-batch_b.json"

    def record(payload):
        payload["route_dir"] = str(run)
        if monitor.is_file():
            payload["flow_processes"] = json.loads(monitor.read_text())
        result_file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return payload

    result_file.write_text(json.dumps({"status": "RUNNING", "route_dir": str(run)}, indent=2) + "\n", encoding="utf-8")
    route_cmd = ["--pdk-root", str(pdk_root), "--run-tag", "batch_b", "--bundle", str(bundle),
                 "--run-dir", str(run), "--timeout-hours", str(timeout/3600), "--memory-mib", str(memory_mib),
                 "--drt-threads", str(drt_threads)]
    mounts = [REPO_ROOT, bundle, run]
    if checkpoint or resume_state:
        if not checkpoint or not resume_state or post_route:
            raise ValueError("detailed routing recovery needs both a checkpoint and its original input state")
        state, odb = Path(resume_state).resolve(strict=True), Path(checkpoint).resolve(strict=True)
        route_cmd += ["--resume-state", str(state), "--router-checkpoint", str(odb), "--from-step", "OpenROAD.DetailedRouting"]
        mounts.extend((state.parent.parent, odb.parent))
    driver = REPO_ROOT / "tapeout_picorv32" / "place_route.py"
    prefix = []
    if container:
        paths = list(dict.fromkeys(mounts))
        binds = [item for path in paths for item in ("-v", f"{path}:{path}")]
        prefix = ["docker", "run", "--rm", "--pull=never", "--network=none", "--cpus=2",
               "--memory", f"{int(memory_mib)}m", "--memory-swap", "4g", "--user", f"{os.getuid()}:{os.getgid()}",
               *binds, "-v", f"{pdk_root}:{pdk_root}:ro",
               "-w", str(REPO_ROOT), "-e", "HOME=/tmp", "-e", "QT_QPA_PLATFORM=offscreen",
               "-e", f"PYTHONPATH={driver.parent / '.work/container_vendor'}:{REPO_ROOT}", container]
        cmd = [*prefix, "python3", str(driver), *route_cmd]
    else:
        cmd = [sys.executable, str(driver), *route_cmd]
    backend_error = None
    if not post_route:
        try:
            _run_logged(cmd, bundle / "physical.log", timeout + 60)
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            backend_error = str(exc)
    artifacts = _signoff_artifacts(run)
    if artifacts is None:
        return record({"status": "FAILED", "detail": backend_error or "physical flow did not emit signoff metrics",
                       "log": str(bundle / "physical.log")})
    metrics, paths = artifacts
    if backend_error is None and not (run / "final" / "metrics.json").is_file():
        backend_error = "backend stopped after writing the manufacturability state"
    gds_files = paths["gds"]
    if len(gds_files) != 1:
        return record({"status": "FAILED", "metrics": metrics, "detail": "no unambiguous final GDSII"})
    spefs = paths["spef"]
    nominal = [p for p in spefs if ".nom." in p.name or "nom" in p.parts[-3:]
               or any(re.search(r"(?:^|_)tt(?:_|$)", part) for part in p.parts[-3:])]
    selected = nominal[0] if len(nominal) == 1 else None
    if selected is None and len(spefs) == 1:
        selected = spefs[0]
    if selected is None:
        return record({"status": "FAILED", "metrics": metrics, "detail": "no unambiguous nominal SPEF"})
    final_gds, final_spef = bundle / "final.gds", bundle / "routed.spef"
    shutil.copyfile(gds_files[0], final_gds)
    shutil.copyfile(selected, final_spef)
    wires = paths["nl"][0] if len(paths["nl"]) == 1 else None
    routed = paths["odb"][0] if len(paths["odb"]) == 1 else None
    native_timing = _post_route_timing(wires, selected, bundle, data)
    lvs_check = _klayout_deck_lvs if lvs_deck else _klayout_gds_lvs
    lvs = lvs_check(prefix, routed, pdk_root, gds_files[0], bundle, data["top"], timeout)
    drc_count = metrics.get("klayout__drc_error__count")
    drc = "PASS" if drc_count == 0 else "FAIL" if drc_count is not None else "UNAVAILABLE"
    return record({"gds": str(final_gds), "spef": str(final_spef), "metrics": metrics, "native_sta": native_timing,
                   "klayout_drc": drc, "klayout_lvs": lvs, "backend_error": backend_error,
                   "status": "PASS" if not backend_error and drc == lvs["status"] == native_timing["status"] == "PASS" else "FAIL"})
