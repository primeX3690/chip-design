"""Apply the same native electro-thermal signoff to each routed PicoRV32 arm."""
import argparse
import json
from pathlib import Path

from evohdl.eda.liberty import load_liberty
from evohdl.eda.multiphysics import signoff
from evohdl.eda.phys_aware import read_spef, read_timing_netlist
from evohdl.eda.sta import Constraints
from evohdl.paths import REPO_ROOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=("evohdl", "abc"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--runs", type=Path, default=REPO_ROOT / "tapeout_picorv32/runs")
    parser.add_argument("--lib", type=Path, default=REPO_ROOT / "libs/sky130_fd_sc_hd__tt_025C_1v80.lib")
    parser.add_argument("--netlist", type=Path)
    parser.add_argument("--def", dest="floorplan", type=Path)
    parser.add_argument("--spef", type=Path)
    args = parser.parse_args()
    root = args.runs / f"{args.arm}_signoff_final" / "final"
    if any((args.netlist, args.floorplan, args.spef)) and not all((args.netlist, args.floorplan, args.spef)):
        parser.error("provide the matched --netlist, --def and --spef together")
    netlist_path = args.netlist or root / "nl/picorv32.nl.v"
    floorplan_path = args.floorplan or root / "def/picorv32.def"
    spef_path = args.spef or root / "spef/nom/picorv32.nom.spef"
    args.out.mkdir(parents=True, exist_ok=True)
    lib = load_liberty(args.lib)
    netlist = read_timing_netlist(netlist_path, "picorv32", lib)
    raw = read_spef(spef_path)
    nets = {netlist.resolve(net) for cell in netlist.cells for net in cell.pins.values()}
    parasitics = {n: v for n, v in raw.items() if n in nets}
    if not parasitics:
        raise ValueError("routed SPEF did not match the placed timing netlist")
    result = signoff(netlist, lib, Constraints(period=50.0, clock_port="clk"), floorplan_path,
                     parasitics=parasitics, output=args.out / "picorv32.json")
    result.update(area_um2=netlist.area(lib), max_frequency_MHz=1000.0 / result["thermal_ir_min_period_ns"],
                  annotated_spef_nets=len(parasitics), sources=[str(p) for p in (netlist_path, floorplan_path, spef_path)])
    (args.out / "metrics.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
