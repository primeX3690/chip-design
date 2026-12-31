"""Measure Batch C and a fresh Yosys+ABC baseline in separate processes."""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from benchmarks.run_v2_batch_a import LIB, pico, read_mapped
from evohdl.eda.defense import DefenseOptions, apply, timing_views
from evohdl.eda.flow import run_flow_rtl
from evohdl.eda.lec import bus_verilog
from evohdl.eda.liberty import load_liberty
from evohdl.eda.netlist import CONST0, CONST1
from evohdl.eda.sta import Constraints, analyze, estimate_power, net_loads


def verify_emitted(expected, actual):
    """Check the emitted netlist is an attributed, pin-preserving graph isomorphism."""
    if (set(expected.inputs), set(expected.outputs)) != (set(actual.inputs), set(actual.outputs)):
        raise ValueError("Batch C print/read changed the circuit interface")
    cells = {c.name: c for c in actual.cells}
    if {c.name for c in expected.cells} != cells.keys():
        raise ValueError("Batch C print/read changed the instance set")
    connections = [(n, n) for n in [CONST0, CONST1, *expected.inputs, *expected.outputs]]
    for cell in expected.cells:
        other = cells[cell.name]
        if cell.type != other.type or cell.pins.keys() != other.pins.keys() or set(cell.attributes) != set(other.attributes):
            raise ValueError(f"Batch C print/read changed {cell.name}")
        connections.extend((net, other.pins[pin]) for pin, net in cell.pins.items())
    forward, backward = {}, {}
    for a, b in connections:
        a, b = expected.resolve(a), actual.resolve(b)
        if forward.setdefault(a, b) != b or backward.setdefault(b, a) != a:
            raise ValueError(f"Batch C print/read changed connectivity at {a}")


def metrics(nl, lib, options, scan):
    cons = Constraints(period=50, clock_port=nl.clock, wire_model="liberty")
    timing, functional, metric_lib = timing_views(nl, lib, options, scan)
    sta = analyze(timing, metric_lib, cons)
    power = estimate_power(functional, metric_lib, cons, physical=nl)
    return {"area_um2": nl.area(lib), "power_mw": power["total_uW"] / 1000,
            "wns_ns": sta.wns, "max_frequency_mhz": 1000 / sta.min_period if sta.min_period > 0 else None}


def pico_protected(work, batch_b, lib):
    proof = json.loads((batch_b / "proof.json").read_text())
    verilog = batch_b / "synth_netlist.v"
    digest = hashlib.sha256(verilog.read_bytes()).hexdigest()
    if proof["se0"] != "EQUIVALENT" or proof["rtl_to_batch_a"] != "EQUIVALENT" or proof["output_sha256"] != digest:
        raise ValueError("PicoRV32 Batch B artifact requires a matching functional-mode proof")
    scan = json.loads((batch_b / "scan_chains.json").read_text())
    base = read_mapped(work, verilog, "picorv32", lib, "batch_b")
    options = DefenseOptions(tmr=True, key_bits=8, secret=0xA7)
    protected, report = apply(base, lib, options, scan=scan)
    output = work / "output.v"
    output.write_text(bus_verilog(protected, lib))
    verify_emitted(protected, read_mapped(work, output, "picorv32", lib, "protected"))
    report.update(metrics(protected, lib, options, scan), batch_b_readback="EQUIVALENT", protected_readback="PASS",
                  scan_enable=0)
    report["lock_output_reach_pct"] = 100 * report["lock_reachable_output_bits"] / report["lock_output_bits"]
    report["locking_targets_pass"] = report["lock_output_reach_pct"] > 90 and report["wrong_key_output_bit_pct"] > 45
    return report


def switching_variance(normal, balanced, lib, count=1024):
    """Variance of settled charge per vector in a precharge/evaluate schedule."""
    rng = random.Random(21)
    patterns = {n: rng.getrandbits(count) for n in normal.inputs}
    mask = (1 << count) - 1
    cons = Constraints(wire_model="liberty")

    def per_cycle(nl, wddl):
        inputs = {**patterns, "sca_eval": mask} if wddl else patterns
        _, _, evaluated = nl.simulate(lib, inputs, nbits=count)
        precharged = nl.simulate(lib, patterns, nbits=count)[2] if wddl else evaluated
        loads = net_loads(nl, lib, cons)
        energy = [0.0] * count
        for net in nl.drivers(lib):
            now, spacer = evaluated[net], precharged[net]
            charge = (loads.get(net, 0.0) * lib.voltage ** 2)  # pJ for each 0-to-1 transition
            # Cyclic previous vector keeps the control sequence comparable.
            prev = (now << 1 | now >> (count - 1)) & mask
            first, second = spacer & ~prev, now & ~spacer
            for i in range(count):
                energy[i] += charge * (((first >> i) & 1) + ((second >> i) & 1))
        return statistics.pvariance(energy)

    before, after = per_cycle(normal, False), per_cycle(balanced, True)
    return {"cycles": count, "baseline_variance_pj2": before, "wddl_variance_pj2": after,
            "variance_reduction_pct": 100 * (before - after) / before if before > 0 else None}


def small_benchmarks(lib):
    controller = """module ctrl(input clk, reset, step, output reg [2:0] state, output reg ready);
always @(posedge clk) begin
  if (reset) begin state <= 0; ready <= 0; end
  else if (step) begin state <= state + 1'b1; ready <= &state; end
end
endmodule"""
    chi = """module chi(input [4:0] a, output [4:0] y);
assign y = a ^ (~{a[0], a[4:1]} & {a[1:0], a[4:2]});
endmodule"""
    chi_reg = """module chi_reg(input clk, input [4:0] a, output reg [4:0] y);
always @(posedge clk) y <= a ^ (~{a[0], a[4:1]} & {a[1:0], a[4:2]});
endmodule"""
    design_options = (
        ("ctrl", controller, DefenseOptions(tmr=True, safe_fsm=True, lockstep=True)),
        ("chi", chi, DefenseOptions(sca=True, sca_modules=("chi",))),
        ("chi_reg", chi_reg, DefenseOptions(tmr=True)),
    )
    results = {top: run_flow_rtl(rtl, top, lib, period=50, effort=1, fast=True, defense_options=options)
               for top, rtl, options in design_options}
    raw = run_flow_rtl(chi, "chi", lib, period=50, effort=1, fast=True)
    reports = {top: result["defense"] for top, result in results.items()}
    reports["chi"]["sca"].update(switching_variance(raw["netlist"], results["chi"]["netlist"], lib))
    for top, rtl, key_bits in (("ctrl", controller, 1), ("chi", chi, 5)):
        protected = run_flow_rtl(rtl, top, lib, period=50, effort=1, fast=True,
                                 defense_options=DefenseOptions(key_bits=key_bits, secret=1))
        reports[f"{top}_locked"] = protected["defense"]
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=("picorv32", "yosys", "small"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--batch-b", type=Path, default=ROOT / "build/v2-batch-b/picorv32")
    args = parser.parse_args()
    work = args.out.resolve()
    work.mkdir(parents=True, exist_ok=True)
    lib = load_liberty(LIB)
    if args.arm == "picorv32":
        report = pico_protected(work, args.batch_b.resolve(), lib)
    elif args.arm == "yosys":
        nl, lib, proof, _ = pico(work, "yosys", lib, 50)
        report = {**metrics(nl, lib, DefenseOptions(), None), "lec": proof["lec"]}
    else:
        report = small_benchmarks(lib)
    (work / "metrics.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))
    return int(args.arm == "picorv32" and not report["locking_targets_pass"])


if __name__ == "__main__":
    raise SystemExit(main())
