"""Prepare a formally checked PicoRV32 scan bundle from the Batch A result."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from benchmarks.run_v2_batch_a import LIB, epfl, read_mapped
from evohdl.eda.cec import sequential_equiv_matched
from evohdl.eda.dft_scan import _scan_match, _source, insert
from evohdl.eda.liberty import load_liberty
from evohdl.eda.openroad_bridge import export_bundle
from evohdl.eda.power_opt import cycle_view
from evohdl.eda.retiming import retime
from evohdl.eda.sta import Constraints


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-a", type=Path, help="Batch A directory with output.v and metrics.json")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--scan-chains", type=int, default=8)
    parser.add_argument("--epfl", action="store_true", help="verify every bundled combinational EPFL benchmark")
    parser.add_argument("--baseline", action="store_true", help="export the freshly mapped Yosys+ABC arm as a physical baseline")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    lib = load_liberty(LIB)
    if args.epfl:
        proof = {}
        for rtl in sorted((ROOT / "benchmarks/epfl").glob("*.v")):
            work = out / rtl.stem
            work.mkdir(exist_ok=True)
            _, _, result, _ = epfl(work, "batch-a", lib, 50, rtl.stem, retiming=True)
            proof[rtl.stem] = result
            print(rtl.stem, result["lec"], flush=True)
        (out / "proof.json").write_text(json.dumps(proof, indent=2) + "\n")
        return
    if not args.batch_a:
        parser.error("supply --batch-a or --epfl")
    source = (ROOT / "tapeout_picorv32/rtl/picorv32.v").read_text()
    metrics = json.loads((args.batch_a / "metrics.json").read_text())
    if metrics.get("lec" if args.baseline else "batch_a_lec") != "EQUIVALENT":
        raise ValueError("Batch A result needs a passing sequential proof")
    source_gate = (args.batch_a / "output.v").resolve()
    expected = metrics.get("output_sha256") or (metrics.get("netlist_sha256") if args.baseline else None)
    if hashlib.sha256(source_gate.read_bytes()).hexdigest() != expected:
        raise ValueError("Batch A netlist differs from the verified artifact")
    original = read_mapped(out, source_gate, "picorv32", lib, "input")
    if args.baseline:
        export_bundle(out, original, lib, source, 50, liberty=LIB)
        (out / "proof.json").write_text(json.dumps({"rtl": metrics["lec"], "method": metrics["proof_engine"]}, indent=2) + "\n")
        return
    original, rt = retime(original, lib, Constraints(period=50, clock_port="clk"))
    scanned, lib, scan = insert(original, lib, args.scan_chains)
    export_bundle(out, scanned, lib, source, 50, scan=scan, liberty=LIB)
    physical = read_mapped(out, out / "synth_netlist.v", "picorv32", lib, "scan_readback")
    by_name = {c.name: c for c in physical.cells}
    original_by_name = {c.name: c for c in original.cells}
    chain_cell = {step["instance"]: step for chain in scan["chains"] for step in chain["cells"]}
    for chain in scan["chains"]:
        previous = chain["scan_in"]
        for step in chain["cells"]:
            actual = by_name[step["instance"]]
            ref = original_by_name[actual.name]
            se, si, pinmap = _scan_match(lib.cells[actual.type], _source(lib.cells[ref.type]))
            if physical.resolve(actual.pins[si]) != physical.resolve(previous) or actual.pins[se] != "scan_enable":
                raise ValueError(f"scan read-back is broken at {actual.name}")
            previous = actual.pins["Q"]
            kept_pins = {p: actual.pins[p] for p in ("CLK", "D", "Q")}
            kept_pins.update({old: actual.pins[new] for new, old in pinmap.items()})
            by_name[actual.name] = replace(actual, type=ref.type, pins=kept_pins)
        if physical.resolve(previous) != physical.resolve(chain["scan_out"]):
            raise ValueError("final scan register is not connected to scan-out")
    for c in physical.cells:
        if (role := lib.cells[c.type].scan_clock_gate) is not None:
            ref = original_by_name[c.name]
            if c.pins[role[3]] != "scan_enable" or not {"DONT_TOUCH", "NO_RETIME"} <= set(c.attributes):
                raise ValueError(f"test ICG is unprotected or disconnected at {c.name}")
            by_name[c.name] = replace(c, type=ref.type, pins=dict(zip(lib.cells[ref.type].clock_gate, (c.pins[p] for p in role[:3]))))
    mode = replace(physical, cells=list(by_name.values()), inputs=original.inputs, outputs=original.outputs)
    state_names = {c.name: f"state{i}" for i, c in enumerate(original.cells) if lib.cells[c.type].is_ff}

    def model(nl):
        domains = {c.pins[role[2]]: c for c in nl.cells if (role := lib.cells[c.type].clock_gate)}
        data = replace(nl, cells=[c for c in nl.cells if lib.cells[c.type].clock_gate is None])
        reduced = cycle_view(data, lib, domains)
        state = {c.pins["Q"]: state_names[c.name] for c in reduced.cells if lib.cells[c.type].is_ff}
        aig = reduced.to_aig(lib)
        for latch in aig.latches:
            latch["name"] = state[latch["name"]]
        return aig

    proof = sequential_equiv_matched(model(original), model(mode), 200_000)
    if proof.status != "EQUIVALENT":
        raise ValueError(f"PicoRV32 scan LEC with SE=0 returned {proof.status}: {proof.reason}")
    if len(chain_cell) != scan["scan_bits"]:
        raise ValueError("scan metadata repeats a register")
    (out / "proof.json").write_text(json.dumps({"rtl_to_batch_a": metrics["batch_a_lec"], "se0": proof.status,
                                             "method": proof.method, "retiming": rt, "scan_bits": scan["scan_bits"],
                                             "scan_chains": len(scan["chains"]), "unscanned": scan["unscanned"],
                                             "output_sha256": hashlib.sha256((out / "synth_netlist.v").read_bytes()).hexdigest()}, indent=2) + "\n")


if __name__ == "__main__":
    main()
