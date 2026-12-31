"""Run one Batch D benchmark arm. Time each arm separately with GNU time -v."""
import argparse
import json
from pathlib import Path
import subprocess

from evohdl.eda.cryo import CryoOptions, pulse_ports, timing_report, write_constraints
from evohdl.eda.flow import run_flow_rtl
from evohdl.eda.lec import bus_verilog, yosys_lec
from evohdl.eda.liberty import load_liberty
from evohdl.eda.phys_aware import read_timing_netlist
from evohdl.eda.sta import estimate_power, parse_sdc

ROOT = Path(__file__).resolve().parents[1]
LIBERTY = ROOT / "libs/tiny_generic.lib"
TOP = "pulse_decode"
RTL = """module pulse_decode(input start_a, start_b, arm, input [7:0] a, b,
    output pulse_direct, pulse_readout, output [7:0] command, output valid);
  assign pulse_direct = start_a;
  assign pulse_readout = start_b & arm;
  assign command = (a + b) ^ {b[3:0], a[7:4]};
  assign valid = arm & ((command[3:0] == 4'b0101) | (command[7:4] == 4'b1010));
endmodule
"""
SDC = """create_clock -name command_ref -period 5.0
set_load 0.009 [get_ports {pulse_direct}]
"""


def yosys_map(work, lib):
    # The bundled fixture predates the standard spelling of the capacitance
    # unit keyword. Supply ABC with the same characterized tables in valid
    # Liberty syntax, including the default template indices it expects.
    text = LIBERTY.read_text(encoding="ascii").replace("capacitance_load_unit", "capacitive_load_unit")
    text = text.replace('time_unit : "1ns";', 'time_unit : "1ns";\n  delay_model : table_lookup;')
    text = text.replace("variable_2 : total_output_net_capacitance;",
                        'variable_2 : total_output_net_capacitance;\n'
                        '    index_1 ("0.02, 0.08, 0.3");\n    index_2 ("0.002, 0.01, 0.04");')
    (work / "map.lib").write_text(text, encoding="ascii")
    path = work / "map.ys"
    path.write_text(f"""read_verilog {TOP}.v
synth -top {TOP} -flatten -noabc
abc -liberty map.lib
opt_clean
write_verilog -noexpr -noattr mapped.v
""", encoding="utf-8")
    with (work / "yosys.log").open("w") as log:
        subprocess.run(["yosys", "-s", path.name], cwd=work, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=300)
    return read_timing_netlist(work / "mapped.v", TOP, lib)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=("300k", "4k", "4k-timing", "77k", "yosys"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    work = args.out.resolve()
    work.mkdir(parents=True, exist_ok=True)
    source = work / f"{TOP}.v"
    source.write_text(RTL, encoding="utf-8")
    (work / f"{TOP}.sdc").write_text(SDC, encoding="utf-8")
    lib = load_liberty(LIBERTY)
    options = CryoOptions(temperature="77K" if args.arm == "77k" else "4K", power_first=args.arm in ("4k", "77k"))
    cryo = None
    proof = None
    if args.arm == "yosys":
        netlist = yosys_map(work, lib)
    else:
        result = run_flow_rtl(RTL, TOP, lib, effort=1, fast=True, jobs=1, sdc_text=SDC,
                              cryo_options=None if args.arm == "300k" else options)
        netlist = result["netlist"]
        lib = result.get("output_library", lib)
        proof = result["verified"]
        cryo = result.get("cryo")
        (work / "mapped.v").write_text(bus_verilog(netlist, lib), encoding="utf-8")
        if cryo:
            write_constraints(work / "mapped.v", netlist, lib, cryo)
    cons = parse_sdc(SDC, netlist)
    timing = cryo or timing_report(netlist, lib, cons, (1, 1), options, pulse_ports(netlist, options))
    power = result["power"]["total_uW"] if cryo else estimate_power(netlist, lib, cons)["total_uW"]
    status, log = yosys_lec([str(source)], TOP, netlist, lib)
    (work / "lec.log").write_text(log + "\n", encoding="utf-8")
    f_max = 1000 / timing["native_min_period_ns"]
    energy = power * cons.period
    metrics = {"arm": args.arm, "voltage_V": lib.voltage, "area_um2": netlist.area(lib),
               "freq_MHz": 1000 / cons.period, "max_freq_MHz": f_max, "total_power_mW": power / 1000,
               "energy_fJ_per_cycle": energy, "edp_fJ_per_MHz": energy / f_max,
               "wns_ns": timing["native_wns_ns"], "pulse_skew_ps": timing["pulse_skew_ps"],
               "pulse_status": timing["pulse_status"], "pulse_buffers": timing.get("pulse_buffers", 0),
               "lec_internal": proof, "lec_yosys": status}
    (work / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(metrics))
    if status != "EQUIVALENT" or proof not in (None, "EQUIVALENT"):
        raise SystemExit("formal equivalence failed")
    if cryo and (not cryo["channel_budget_met"] or cryo["pulse_status"] != "MET"):
        raise SystemExit("cryogenic timing or power budget violated")


if __name__ == "__main__":
    main()
