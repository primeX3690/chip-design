"""Export a cycle-accurate scalar netlist as a C library and co-simulation FMUs."""
from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import shutil
import subprocess
import uuid
import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from evohdl.eda import native
from evohdl.eda.liberty import _unit_scale
from evohdl.eda.sta import net_loads
from evohdl.paths import REPO_ROOT


def _pin_model(nl, lib, cons):
    ports = []
    clock = cons.clock_port or nl.clock
    for cell in nl.cells:
        model = lib.cells[cell.type]
        if model.is_ff:
            attrs = model.sequential[0][1] if len(model.sequential) == 1 else {}
            if (attrs.get("next_state") != "D" or attrs.get("clocked_on") != "CLK" or
                    "clear" in attrs or "preset" in attrs or nl.resolve(cell.pins.get("CLK", "")) != clock or
                    model.output_pins != ["Q"]):
                raise ValueError(f"unsupported sequential HIL cell {cell.name}; use the scalar, synchronous cycle view")
        elif model.latch or model.ff_bank or model.clock_gate or model.scan_clock_gate:
            raise ValueError(f"unsupported stateful HIL cell {cell.name}; use the scalar, synchronous cycle view")
        elif clock and any(nl.resolve(cell.pins[p]) == clock for p in model.input_pins):
            raise ValueError(f"HIL uses an implicit cycle clock; {cell.name} uses that clock as data")
    ordered = replace(nl, cells=nl.topo_cells(lib))
    names, a, _ = native.flatten(ordered, lib)
    ports += [(name, int(idx), True) for name, idx in zip(nl.inputs, a["in_ids"]) if name != clock]
    ports += [(name, int(idx), False) for name, idx in zip(nl.outputs, a["out_ids"])]
    if len({p[0] for p in ports}) != len(ports) or {"power_W", "junction_C"} & {p[0] for p in ports}:
        raise ValueError("HIL requires unique port names that differ from the telemetry names")
    return ports, names, a, clock


def _model(nl, lib, cons, parasitics, physics):
    ports, names, a, clock = _pin_model(nl, lib, cons)
    loads = net_loads(nl, lib, cons, parasitics)
    cap = loads.pop(clock, 0.0)
    leak_scale = _unit_scale(lib.leakage_unit, {"w": 1, "mw": 1e-3, "uw": 1e-6, "nw": 1e-9, "pw": 1e-12}, 1e-9)
    leak = sum(lib.cells[c.type].leakage for c in nl.cells) * leak_scale
    settings = {"cycle_s": cons.period * 1e-9, "leakage_w": leak, "clock_cap_pf": cap,
                "voltage_v": lib.voltage, "ambient_c": 25.0, "thermal_k_w": 50.0, "thermal_tau_s": 0.005}
    if physics:
        settings["ambient_c"] = physics["ambient_C"]
        if physics["power_mW"] > 0:
            settings["thermal_k_w"] = 1000 * (physics["junction_peak_C"] - settings["ambient_c"]) / physics["power_mW"]
    lines = ["#pragma once", f"static constexpr int net_count = {len(names)};"]
    for name, value in settings.items():
        if not math.isfinite(value):
            raise ValueError(f"non-finite HIL model coefficient {name}")
        lines.append(f"static constexpr double {name} = {value!r};")
    gates = [f"{{UINT64_C({int(tt)}), {int(size)}, {{{', '.join(map(str, pins))}}}, {int(out)}}}"
             for tt, size, pins, out in zip(a["tt"], a["m"], a["inn"].reshape(-1, 6), a["out"])]
    registers = [f"{{{q}, {d}}}" for q, d in zip(a["ffq"], a["ffd"])]
    pin_records = [f"{{{json.dumps(name)}, {net}, {'true' if active else 'false'}}}" for name, net, active in ports]
    for kind, label, records in (("Gate", "gates", gates), ("Flop", "flops", registers), ("Port", "ports", pin_records),
                                  ("double", "load_pf", [repr(float(loads.get(n, 0))) for n in names])):
        lines.extend([f"static constexpr std::array<{kind}, {len(records)}> {label} = {{{{",
                      ",\n".join(records), "}};"])
    model = "\n".join(lines) + "\n"
    token = "{" + str(uuid.uuid5(uuid.NAMESPACE_OID, hashlib.sha256(model.encode()).hexdigest())) + "}"
    model += f"static constexpr char model_token[] = {json.dumps(token)};\n"
    return ports, settings, model, token


def _model_description(ports, settings, top, token, major):
    v2 = major == 2
    key = "guid" if v2 else "instantiationToken"
    root = ET.Element("fmiModelDescription", {"fmiVersion": f"{major}.0", "modelName": top,
                      key: token, "generationTool": "EvoHDL"})
    interface = ET.SubElement(root, "CoSimulation", modelIdentifier=top, canHandleVariableCommunicationStepSize="true")
    if not v2:
        interface.set("fixedInternalStepSize", str(settings["cycle_s"]))
    units = ET.SubElement(root, "UnitDefinitions")
    for unit, base in (("W", {"kg": "1", "m": "2", "s": "-3"}), ("degC", {"K": "1", "offset": "273.15"})):
        ET.SubElement(ET.SubElement(units, "Unit", name=unit), "BaseUnit", base)
    ET.SubElement(root, "DefaultExperiment", startTime="0", stepSize=str(settings["cycle_s"]))
    variables = ET.SubElement(root, "ModelVariables")
    out_ids = []
    public = [(p[0], p[2], None) for p in ports] + [("power_W", False, "W"), ("junction_C", False, "degC")]
    for vr, (name, inp, unit) in enumerate(public):
        attr = {"name": name, "valueReference": str(vr), "causality": "input" if inp else "output", "variability": "discrete"}
        values = {"start": "0"} if inp else {}
        if not inp:
            attr["initial"] = "calculated"
            out_ids.append(vr + int(v2))
        if unit:
            values["unit"] = unit
        if v2:
            ET.SubElement(ET.SubElement(variables, "ScalarVariable", attr), "Real", values)
        else:
            ET.SubElement(variables, "Float64", attr | values)
    structure = ET.SubElement(root, "ModelStructure")
    if v2:
        for section in ("Outputs", "InitialUnknowns"):
            parent = ET.SubElement(structure, section)
            for ref in out_ids:
                ET.SubElement(parent, "Unknown", index=str(ref))
    else:
        for kind in ("Output", "InitialUnknown"):
            for ref in out_ids:
                ET.SubElement(structure, kind, valueReference=str(ref))
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def export_model(path, nl, lib, cons, parasitics=None, *, physics=None):
    if not math.isfinite(cons.period) or cons.period <= 0 or not math.isfinite(lib.voltage) or lib.voltage <= 0:
        raise ValueError("HIL requires positive supply voltage and cycle period")
    host = platform.system()
    arch = platform.machine().lower()
    if arch in ("x86_64", "amd64") and host in ("Linux", "Windows"):
        fmi2, fmi3, suffix, link = ("linux64", "x86_64-linux", ".so", "-fPIC -shared") if host == "Linux" else (
            "win64", "x86_64-windows", ".dll", "-shared -static-libstdc++ -static-libgcc")
    else:
        raise ValueError("the HIL exporter currently builds x86-64 Linux or Windows FMUs")
    if not shutil.which("make"):
        raise ValueError("exporting a native HIL model requires GNU make and a C++17 compiler")
    ports, settings, model, token = _model(nl, lib, cons, parasitics, physics)
    dst = Path(path).resolve()
    dst.mkdir(parents=True, exist_ok=True)
    for item in ("evohil.h", "sys_cosim_bridge.cpp"):
        shutil.copyfile(REPO_ROOT / "native" / item, dst / item)
    (dst / "evohil_model.hpp").write_text(model, encoding="utf-8")
    top = "evohil_model"
    binary = dst / (top + suffix)
    (dst / "Makefile").write_text(f"{binary.name}: sys_cosim_bridge.cpp evohil.h evohil_model.hpp\n"
                                  f"\t$(CXX) -std=c++17 -O2 {link} -o $@ sys_cosim_bridge.cpp\n", encoding="utf-8")
    build = subprocess.run(["make", "-j2"], cwd=dst, text=True, capture_output=True,
                           env={**os.environ, "OMP_NUM_THREADS": "2", "EVOHDL_MAX_THREADS": "2"}, timeout=180)
    if build.returncode:
        raise ValueError(f"C++17 HIL build failed\n{build.stderr[-2500:]}")
    payload = {"abi": 1, "top": nl.name, **settings, "pins": [{"index": i, "name": n, "input": inp}
                for i, (n, _, inp) in enumerate(ports)], "library": str(binary)}
    for major, folder in ((2, fmi2), (3, fmi3)):
        fmu = dst / f"{top}_fmi{major}.fmu"
        with ZipFile(fmu, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("modelDescription.xml", _model_description(ports, settings, top, token, major))
            archive.write(binary, f"binaries/{folder}/{binary.name}")
        payload[f"fmi{major}"] = str(fmu)
    (dst / "evohil.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload
