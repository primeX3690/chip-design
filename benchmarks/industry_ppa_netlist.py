"""Shared state boundaries, cut-point proofs, and structural netlist lint."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from evohdl.eda.aig import Aig
from evohdl.eda.liberty import eval_function
from evohdl.eda.netlist import CONST0, CONST1, NCell, Netlist
from evohdl.eda.opt import _build_tt


CONE = "evohdl_industry_cone"
CONSTANTS = {"0": CONST0, "1": CONST1}


def net_name(bit):
    if isinstance(bit, int):
        return f"n{bit}"
    if bit in CONSTANTS:
        return CONSTANTS[bit]
    raise ValueError(f"unknown or high-impedance bit {bit!r}")


def port_signature(module):
    return {name: (p["direction"], len(p["bits"]), p.get("offset", 0), p.get("upto", 0), p.get("signed", 0))
            for name, p in module["ports"].items()}


@dataclass
class Boundaries:
    sources: dict
    sinks: dict
    state: dict
    signature: dict
    clocks: tuple
    state_init: dict


def boundaries(module, library, *, mapped=False):
    sources, sinks, states, signature = {}, {}, {}, {}
    for name, port in sorted(module["ports"].items()):
        if port["direction"] not in ("input", "output"):
            raise ValueError(f"unsupported top-level port direction on {name}")
        terminals = sources if port["direction"] == "input" else sinks
        terminals.update({("port", name, i): bit for i, bit in enumerate(port["bits"])})
    top_inputs = {bit: name for (_, name, _), bit in sources.items()}
    clocks = set()
    init_by_bit = {}
    for net in module.get("netnames", {}).values():
        if init := net.get("attributes", {}).get("init"):
            init_by_bit.update(zip(net["bits"], reversed(init)))
    state_init = {}
    for name, cell in sorted(module["cells"].items()):
        kind = cell["type"]
        if kind == "$scopeinfo" and not mapped:
            continue
        definition = library.cells.get(kind)
        if definition is None:
            if mapped or kind.startswith(("$_DFF", "$_SDFF", "$_DLATCH", "$dff", "$dlatch")):
                raise ValueError(f"unmapped or unknown cell {kind} at {name}")
            continue
        if not definition.is_ff:
            continue
        states[name] = cell
        pins = cell["connections"]
        signature[name] = (kind, sorted(pins), cell.get("parameters", {}))
        for pin, bits in sorted(pins.items()):
            if len(bits) != 1 or pin not in definition.pins:
                raise ValueError(f"invalid state pin {kind}.{pin}")
            direction = definition.pins[pin].direction
            label = ("state", name, pin)
            if direction == "output":
                sources[label] = bits[0]
                if init_by_bit.get(bits[0], "x") != "x":
                    state_init[label] = init_by_bit[bits[0]]
            elif direction == "input":
                sinks[label] = bits[0]
            else:
                raise ValueError(f"unsupported state pin direction {kind}.{pin}")
        clock_pin = (definition.ff_clocked_on or "").strip("!() ")
        if pins.get(clock_pin, [None])[0] in top_inputs:
            clocks.add(top_inputs[pins[clock_pin][0]])
    return Boundaries(sources, sinks, states, signature, tuple(sorted(clocks)), state_init)


def cut_design(module, boundary):
    """Return a common combinational module and a wrapper that keeps state cells and physical ports."""
    input_bits = dict.fromkeys(boundary.sources.values())
    output_bits = dict.fromkeys(bit for bit in boundary.sinks.values() if bit not in input_bits and bit not in CONSTANTS)
    ports = {f"i{i}": {"direction": "input", "bits": [bit]} for i, bit in enumerate(input_bits)}
    ports.update({f"o{i}": {"direction": "output", "bits": [bit]} for i, bit in enumerate(output_bits)})
    cone = {"ports": ports, "netnames": {n: {"hide_name": 0, "bits": p["bits"]} for n, p in ports.items()},
            "cells": {n: c for n, c in module["cells"].items()
                      if n not in boundary.state and c["type"] != "$scopeinfo"}}
    wrapper = {**module, "cells": dict(boundary.state)}
    if output_bits:
        wrapper["cells"]["evohdl_logic"] = {
            "hide_name": 0, "type": CONE, "parameters": {}, "attributes": {},
            "port_directions": {n: p["direction"] for n, p in ports.items()},
            "connections": {n: p["bits"] for n, p in ports.items()},
        }
        if "evohdl_logic" in boundary.state:
            raise ValueError("reserved wrapper instance name conflicts with a state cell")
    return cone, wrapper


def model_signature(aig):
    structure = [aig.inputs, aig.outputs, aig.kind, aig.f0, aig.f1]
    return hashlib.sha256(json.dumps(structure, separators=(",", ":")).encode()).hexdigest()


def expand_reference(aig, cone, boundary):
    result = aig
    port_lits = dict(aig.inputs + aig.outputs)
    values = {"0": 0, "1": 1, **{p["bits"][0]: port_lits[n] for n, p in cone["ports"].items()}}
    result.outputs = []
    for i, bit in enumerate(boundary.sinks.values()):
        result.add_output(f"sink{i}", values[bit])
    return result


def lint(module, library):
    driven = {}
    consumers = set()

    def drive(bit, name):
        if not isinstance(bit, int):
            raise ValueError(f"{name} drives a constant")
        if bit in driven:
            raise ValueError(f"multiple drivers on bit {bit}: {driven[bit]} and {name}")
        driven[bit] = name

    for name, p in module["ports"].items():
        for bit in p["bits"]:
            if p["direction"] == "input":
                drive(bit, name)
            else:
                consumers.add(bit)
    for name, cell in module["cells"].items():
        model = library.cells[cell["type"]]
        pins = cell["connections"]
        required = set(model.input_pins)
        if not required <= pins.keys() or not pins.keys() <= set(model.pins):
            raise ValueError(f"missing or invalid pin binding on {name} ({model.name})")
        for pin, bits in pins.items():
            if not bits:  # unused outputs, such as an unused complementary flop output
                if pin in required:
                    raise ValueError(f"floating input pin {name}.{pin}")
                continue
            if len(bits) != 1:
                raise ValueError(f"non-scalar binding on {name}.{pin}")
            bit = bits[0]
            net_name(bit)
            if pin in model.output_pins:
                drive(bit, f"{name}.{pin}")
            elif pin in required:
                consumers.add(bit)
            else:
                raise ValueError(f"unsupported direction on {name}.{pin}")
    floating = consumers - driven.keys() - CONSTANTS.keys()
    if floating:
        raise ValueError(f"{len(floating)} undriven top outputs or cell inputs")


def read_mapped_module(module, top, library):
    """Build a scalar-pin netlist from the elaborated Yosys connectivity."""
    lint(module, library)
    named, aliases = {}, {}
    for name, port in module["ports"].items():
        if port.get("upto"):
            raise ValueError("ascending port ranges require a lossless mapped netlist reader")
        for index, bit in enumerate(port["bits"], port.get("offset", 0)):
            label = name if len(port["bits"]) == 1 else f"{name}[{index}]"
            if port["direction"] == "input":
                named[bit] = label
            else:
                aliases[label] = bit

    def net(bit):
        return named[bit] if bit in named else net_name(bit)

    cells = []
    for name, cell in module["cells"].items():
        pins = {pin: net(bits[0]) for pin, bits in cell["connections"].items() if bits}
        attributes = tuple(a for a in ("DONT_TOUCH", "NO_RETIME", "keep")
                           if "1" in cell.get("attributes", {}).get(a, ""))
        cells.append(NCell(name, cell["type"], pins, attributes))
    ports = list(named.values())
    return Netlist(top, ports, list(aliases), cells, {label: net(bit) for label, bit in aliases.items()},
                   "clk" if "clk" in ports else None)


def proof_aig(module, library, boundary):
    """Read the emitted gate connectivity with physical state pins as proof terminals."""
    logic = Netlist(CONE)
    logic.inputs = [net_name(bit) for bit in boundary.sources.values()]
    for i, bit in enumerate(boundary.sinks.values()):
        name = f"sink{i}"
        logic.outputs.append(name)
        logic.aliases[name] = net_name(bit)
    for name, cell in module["cells"].items():
        if name not in boundary.state:
            logic.add_cell(cell["type"], {p: net_name(bits[0]) for p, bits in cell["connections"].items() if bits})
    if all(len(library.cells[c.type].output_pins) == 1 for c in logic.cells):
        return logic.to_aig(library)
    # Some Liberty cells expose more than one combinational function.
    aig = Aig()
    values = {CONST0: 0, CONST1: 1}
    values.update({name: aig.new_input(name) for name in logic.inputs})
    pending = []
    for cell in logic.cells:
        model = library.cells[cell.type]
        inputs = model.input_pins
        for out in model.output_pins:
            if out in cell.pins:
                if len(inputs) > 8 or model.pins[out].expr is None:
                    raise ValueError(f"unsupported function on {model.name}.{out}")
                pending.append((cell.pins[out], [cell.pins[p] for p in inputs], model.pins[out].expr, inputs))
    while pending:
        waiting = []
        for net, fanin, expr, pins in pending:
            if any(bit not in values for bit in fanin):
                waiting.append((net, fanin, expr, pins))
                continue
            truth = sum(eval_function(expr, {p: (i >> j) & 1 for j, p in enumerate(pins)}) << i
                        for i in range(1 << len(pins)))
            values[net] = _build_tt(aig, truth, len(pins), [values[bit] for bit in fanin])
        if len(waiting) == len(pending):
            raise ValueError("combinational cycle in mapped netlist")
        pending = waiting
    for name in logic.outputs:
        aig.add_output(name, values[logic.aliases[name]])
    return aig
