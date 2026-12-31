"""Synthesize an explicit chain of reusable RTL blocks through native region ILMs."""
from __future__ import annotations

import hashlib
import json
import math
import re
import tempfile
from array import array
from dataclasses import dataclass, replace
from pathlib import Path
from shutil import copyfileobj

from distributed.macro import write_boundary_catalog
from evohdl.eda import native_hier as nh
from evohdl.eda.defense import DefenseOptions, timing_views
from evohdl.eda.flow import run_flow_rtl
from evohdl.eda.native_sta import FlatSta
from evohdl.eda.sta import Constraints
from evohdl.eda.streaming import _san_ports


@dataclass(frozen=True)
class Block:
    name: str
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    clock: str | None
    modes: dict[str, str]
    diagnostics: tuple[str, ...]
    digest: bytes
    report: dict

    @property
    def id(self):
        return int.from_bytes(self.digest[:8], "little")


def _enabled(options):
    return {p for p, active in {"tmr": options.tmr, "set": options.set_guard_cell, "lock": options.key_bits,
                               "sca": options.sca, "fsm": options.safe_fsm, "lockstep": options.lockstep}.items() if active}


def _block_options(selected, options, name):
    if not set(selected) <= _enabled(options):
        raise ValueError(f"{name} selects a protection pass that its CLI options did not enable")
    return replace(options, tmr="tmr" in selected, safe_fsm="fsm" in selected, key_bits=options.key_bits if "lock" in selected else 0,
                   sca="sca" in selected, sca_modules=(), lockstep="lockstep" in selected,
                   set_delay_cell=options.set_delay_cell if "set" in selected else None,
                   set_guard_cell=options.set_guard_cell if "set" in selected else None)


def _map_block(name, spec, options, root, library, hl, store, spool, period):
    options = _block_options(spec.get("passes", []), options, name)
    rtl = (root / spec["rtl"]).read_text(encoding="utf-8")
    result = run_flow_rtl(rtl, spec.get("top", name), library, name=name, effort=1, fast=True, period=period,
                          defense_options=options if spec.get("passes") else None)
    if result["verified"] != "EQUIVALENT":
        raise ValueError(f"{name} requires a passing mapped-block LEC")
    nl, aig = result["netlist"], result["opt_aig"]
    # Use the proven undisturbed port order, even when the physical block
    # exposes additional key, phase, or diagnostic ports.
    data_in = [p for p, _ in aig.inputs if p != nl.clock]
    data_out = [p for p, _ in aig.outputs]
    if not data_in or not data_out:
        raise ValueError(f"{name} needs at least one data input and output")
    mode = {p: p for p in nl.inputs if p not in data_in and p != nl.clock}
    diagnostics = [p for p in nl.outputs if p not in data_out]
    physical = nl.to_verilog(library)
    digest = hashlib.sha256(hl.lib_hash.tobytes() + rtl.encode() + physical.encode()).digest()
    timing, _, model = timing_views(nl, library, options, None)
    timing = replace(timing, inputs=[*data_in, *(p for p in timing.inputs if p not in data_in)],
                     outputs=[*data_out, *diagnostics])
    flat = FlatSta(timing, model, Constraints(period=period, clock_port=nl.clock))
    if flat.tl.cell_names != hl.tl.cell_names:
        raise ValueError(f"{name} uses timing types outside the shared region library")
    shell = nh.put_region_ilm(store, flat, int.from_bytes(digest[:8], "little"), len(data_in), len(data_out))
    if spec.get("passes"):
        store.put(nh.TK_BLOB, int.from_bytes(digest[:8], "little"), physical.encode())
    spool.write(physical)
    ports = _san_ports(nl)
    report = {"lec": result["verified"], "defense": result.get("defense", {}), "ilm": shell,
              "data_input_ports": data_in, "data_output_ports": data_out, "diagnostics": diagnostics}
    return Block(name, tuple(ports[p] for p in data_in), tuple(ports[p] for p in data_out), ports.get(nl.clock),
                 {ports[p]: p for p in mode}, tuple(ports[p] for p in diagnostics), digest, report)


def _write_top(out, top, layouts, blocks, options):
    first, last = blocks[layouts[0][0]], blocks[layouts[-1][0]]
    modes = {mode for block in blocks.values() for mode in block.modes.values()}
    n_status = sum(len(blocks[name].diagnostics) * count for name, count in layouts)
    ports = [f"input [{len(first.inputs) - 1}:0] data_in", f"output [{len(last.outputs) - 1}:0] data_out"]
    if any(block.clock for block in blocks.values()):
        ports.append("input clk")
    if "sca_eval" in modes:
        ports.append("input sca_eval")
    if any(p.startswith("key_in[") for p in modes):
        ports.append(f"input [{options.key_bits - 1}:0] key_in")
    if n_status:
        ports.append(f"output [{n_status - 1}:0] defense_status")
    out.write(f"module {top}(\n  " + ",\n  ".join(ports) + "\n);\n")
    total = sum(count for _, count in layouts)
    i, slot = 0, 0
    previous = "data_in"
    for name, count in layouts:
        block = blocks[name]
        for _ in range(count):
            bus = f"tile_{i}" if i + 1 < total else "data_out"
            if i + 1 < total:
                out.write(f"  wire [{len(block.outputs) - 1}:0] {bus};\n")
            conn = [(p, f"{previous}[{k}]") for k, p in enumerate(block.inputs)]
            conn += [(p, f"{bus}[{k}]") for k, p in enumerate(block.outputs)]
            conn += list(block.modes.items())
            if block.clock:
                conn.append((block.clock, "clk"))
            for port in block.diagnostics:
                conn.append((port, f"defense_status[{slot}]"))
                slot += 1
            out.write(f"  {name} u{i} (" + ", ".join(f".{pin}({net})" for pin, net in conn) + ");\n")
            previous, i = bus, i + 1
    out.write("endmodule\n")


def synthesize(manifest, library, options: DefenseOptions, output, store_path, period=5.0, region_tiles=32):
    """Stream unique mapped blocks into the existing out-of-core region flow."""
    manifest, output, store_path = Path(manifest), Path(output), Path(store_path)
    design = json.loads(manifest.read_text(encoding="utf-8"))
    top, specs = design["top"], design["modules"]
    layouts = [(row, 1) if isinstance(row, str) else (row["module"], row["count"]) for row in design["placements"]]
    if not math.isfinite(period) or period <= 0:
        raise ValueError("the region timing period must be positive and finite")
    if not 1 <= region_tiles <= 32 or not layouts or any(type(count) is not int or count < 1 or name not in specs for name, count in layouts):
        raise ValueError("supply known modules, positive placement counts, and a region width in 1..32")
    if top in specs or not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in [top, *specs]):
        raise ValueError("top and block names must be distinct Verilog identifiers")
    placed = {name: set(specs[name].get("passes", ())) for name, _ in layouts}
    requested = _enabled(options)
    missing = requested - set().union(*placed.values())
    if missing:
        raise ValueError(f"no placed block selects the enabled passes {', '.join(sorted(missing))}")
    if options.sca_modules and {name for name, passes in placed.items() if "sca" in passes} != set(options.sca_modules):
        raise ValueError("--sca-modules must match the placed blocks selecting the sca pass")
    hl = nh.HierLib(library)
    with tempfile.TemporaryDirectory(dir=store_path.parent) as work:
        work = Path(work)
        temp_store = work / "design.evt"
        blocks = {}
        with (work / "leaves.v").open("w+", encoding="utf-8") as spool:
            with nh.TileStoreW(temp_store) as store:
                for name, _ in layouts:
                    if name not in blocks:
                        blocks[name] = _map_block(name, specs[name], options, manifest.parent, library, hl, store, spool, period)
            ids, ni, no = array('Q'), array('i'), array('i')
            for name, count in layouts:
                b = blocks[name]
                if (no and no[-1] != len(b.inputs)) or (count > 1 and len(b.outputs) != len(b.inputs)):
                    raise ValueError(f"{name} has incompatible chained data-port widths")
                ids.extend(array('Q', [b.id]) * count)
                ni.extend(array('i', [len(b.inputs)]) * count)
                no.extend(array('i', [len(b.outputs)]) * count)
            catalog = work / "boundaries.evt"
            write_boundary_catalog(catalog, ni, no, region_tiles)
            regions = nh.finish_regions(hl, {"period": period, "global_size": 0}, temp_store, catalog, region_tiles,
                                        ids, ni, no, [b.id for b in blocks.values()], [1] * len(blocks),
                                        [b.digest for b in blocks.values()])
            if regions["region_local_verdict"] != 1 or regions["miter_verdict"] != 1:
                raise ValueError("region wiring LEC failed")
            with output.open("w", encoding="utf-8") as stream:
                _write_top(stream, top, layouts, blocks, options)
                spool.seek(0)
                copyfileobj(spool, stream)
        temp_store.replace(store_path)
    return {"top": top, "lec": "EQUIVALENT", "placements": layouts, "regions": regions,
            "blocks": {name: {"tile_id": f"{b.id:016x}", **b.report} for name, b in blocks.items()}}
