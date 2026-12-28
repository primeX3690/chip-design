"""Load a pre-mapped PicoRV32 netlist into OpenLane 2 Classic."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from openlane.common import Path as ConfigPath, set_tpe
from openlane.config import Variable
from openlane.flows import Flow
from openlane.state import DesignFormat, State
from openlane.steps import Magic, OpenROAD, Step
from openlane.steps.common_variables import rsz_variables
from openlane.steps.verilator import Lint

HERE = Path(__file__).resolve().parent


class ExternalNetlist(Step):
    id = "PicoRV32.ExternalNetlist"
    name = "Load formally checked SKY130 netlist"
    inputs = []
    outputs = [DesignFormat.NETLIST, DesignFormat.JSON_HEADER]
    config_vars = [Variable("EXTERNAL_NETLIST", ConfigPath, "Formally checked SKY130 gate-level Verilog"),
                   next(var for var in Lint.config_vars if var.name == "VERILOG_FILES")]

    def run(self, state_in, **kwargs):
        source = Path(self.config["EXTERNAL_NETLIST"])
        step_dir = Path(self.step_dir)
        shutil.copyfile(source, step_dir / "input.v")
        design = self.config["DESIGN_NAME"]
        netlist = step_dir / f"{design}.nl.v"
        header = step_dir / f"{design}.h.json"
        sources = self.config["VERILOG_FILES"]
        for i, rtl in enumerate(sources):
            shutil.copyfile(rtl, step_dir / f"rtl_{i}.v")
        # Bind physical tie and buffer cells to constant and feedthrough nets.
        # No ABC, generic synthesis, or cell re-mapping runs in this step.
        commands = ["read_verilog input.v", f"hierarchy -top {design}",
                    "hilomap -singleton -hicell sky130_fd_sc_hd__conb_1 HI -locell sky130_fd_sc_hd__conb_1 LO",
                    "insbuf -buf sky130_fd_sc_hd__buf_1 A X", f"write_verilog -noexpr {netlist.name}",
                    "design -reset", "read_verilog -sv " + " ".join(f"rtl_{i}.v" for i in range(len(sources))),
                    f"hierarchy -check -top {design}",
                    "proc", "flatten", "opt_clean -purge", f"write_json {header.name}"]
        (step_dir / "physical_netlist.ys").write_text("\n".join(commands) + "\n", encoding="utf-8")
        with (step_dir / "physical_netlist.log").open("w", encoding="utf-8") as log:
            subprocess.run(["yosys", "-Q", "-s", "physical_netlist.ys"], cwd=step_dir,
                           stdout=log, stderr=subprocess.STDOUT, check=True)
        return {DesignFormat.NETLIST: ConfigPath(str(netlist)), DesignFormat.JSON_HEADER: ConfigPath(str(header))}, {}


class PinPlacement(OpenROAD.IOPlacement):
    id = "PicoRV32.IOPlacement"

    def get_script_path(self):
        original = Path(super().get_script_path()).read_text(encoding="utf-8")
        script = Path(self.step_dir) / "ioplacer.tcl"
        # OpenROAD 2026 treats the old random-seed option as a request to skip pin placement.
        script.write_text(original.replace("\t-random_seed 42 \\\n", ""), encoding="utf-8")
        return str(script)


class MidRouteTiming(OpenROAD.STAMidPNR):
    def get_script_path(self):
        original = Path(super().get_script_path()).read_text(encoding="utf-8")
        script = Path(self.step_dir) / "corner.tcl"
        # The PDK supplies RC in set_rc.tcl. Use the public placement estimator on newer OpenROAD builds.
        script.write_text(original.replace("elseif { [rsz::check_corner_wire_cap] } {", "else {"), encoding="utf-8")
        return str(script)


class DetailedRouting(OpenROAD.DetailedRouting):
    def get_script_path(self):
        original = Path(super().get_script_path()).read_text(encoding="utf-8")
        old = "detailed_route\\\n    -bottom_routing_layer $min_layer\\\n    -top_routing_layer $max_layer\\\n"
        new = ("set_routing_layers -signal ${min_layer}-${max_layer}\n"
               "file mkdir $::env(STEP_DIR)/snapshots\n"
               "set_debug_level DRT snapshot 1\n"
               "detailed_route_debug -snapshot_dir $::env(STEP_DIR)/snapshots\n\n"
               "detailed_route\\\n")
        script = Path(self.step_dir) / "drt.tcl"
        script.write_text(original.replace(old, new), encoding="utf-8")
        return str(script)


class ProtectedGlobalPlacement(OpenROAD.GlobalPlacement):
    config_vars = OpenROAD.GlobalPlacement.config_vars + [v for v in rsz_variables
                                                           if v.name in {"RSZ_DONT_TOUCH_RX", "RSZ_DONT_TOUCH_LIST"}]

    def get_script_path(self):
        original = Path(super().get_script_path()).read_text(encoding="utf-8")
        command = "global_placement {*}$arg_list"
        protection = ("source $::env(SCRIPTS_DIR)/openroad/common/resizer.tcl\n"
                      "set_dont_touch_objects\n" + command + "\nunset_dont_touch_objects")
        script = Path(self.step_dir) / "protected_gpl.tcl"
        script.write_text(original.replace(command, protection), encoding="utf-8")
        return str(script)


class MagicStreamOut(Magic.StreamOut):
    def run(self, state_in, **kwargs):
        from klayout import db

        views, metrics = super().run(state_in, **kwargs)
        path = Path(views[DesignFormat.MAG_GDS])
        layout = db.Layout()
        layout.read(str(path))
        top = layout.cell(self.config["DESIGN_NAME"])
        layer = layout.find_layer(235, 4)  # SKY130 placement and routing boundary
        if top is None or layer is None:
            raise ValueError(f"Missing SKY130 top-level boundary in {path}")
        expected = db.DBox(*map(float, state_in.metrics["design__die__bbox"].split())).to_itype(layout.dbu)
        shapes = top.shapes(layer)
        boundary = db.Region(shapes).merged()
        if (boundary ^ db.Region(expected)).is_empty():
            return views, metrics

        # This Magic/PDK combination can write the top FIXED_BBOX at twice the DEF size.
        # Require that exact rectangle before correcting the marker and rerunning full XOR.
        doubled = db.Box(expected.left, expected.bottom,
                         expected.left + 2 * expected.width(), expected.bottom + 2 * expected.height())
        if not (boundary ^ db.Region(doubled)).is_empty():
            raise ValueError(f"Unexpected Magic stream-out boundary {boundary.bbox()} for DEF die {expected}")
        shapes.clear()
        shapes.insert(expected)
        corrected = path.with_suffix(".corrected.gds")
        layout.write(str(corrected))
        corrected.replace(path)
        if primary := views.get(DesignFormat.GDS):
            shutil.copyfile(path, primary)
        print(f"Corrected the top-level SKY130 boundary to DEF coordinates {expected}", flush=True)
        return views, metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdk-root", type=Path, required=True, help="Directory containing sky130A")
    parser.add_argument("--arm", choices=("evohdl", "abc_liberty"), default="evohdl")
    parser.add_argument("--run-tag", required=True)
    parser.add_argument("--bundle", type=Path, help="EvoHDL handoff bundle")
    parser.add_argument("--run-dir", type=Path, help="explicit physical run directory")
    parser.add_argument("--memory-mib", type=float, default=2700)
    parser.add_argument("--drt-threads", type=int, choices=(1, 2), default=2)
    parser.add_argument("--timeout-hours", type=float, default=6, help="Wall-clock limit for this physical run")
    parser.add_argument("--resume-at-pins", type=Path, help="OpenLane state_out.json after pre-I/O global placement")
    parser.add_argument("--resume-state", type=Path, help="OpenLane checkpoint with valid input views")
    parser.add_argument("--from-step", help="First Classic step to run after loading --resume-state")
    parser.add_argument("--router-checkpoint", type=Path, help="TritonRoute snapshot to load when resuming detailed routing")
    args = parser.parse_args()
    if bool(args.resume_state) != bool(args.from_step) or (args.resume_state and args.resume_at_pins):
        parser.error("use --resume-state with --from-step, or use --resume-at-pins")
    if args.router_checkpoint and args.from_step != DetailedRouting.id:
        parser.error("--router-checkpoint requires --from-step OpenROAD.DetailedRouting")
    resume = args.resume_at_pins or args.resume_state
    from synthesize import monitor, write_json

    if os.environ.get("PICORV32_IN_OPENLANE") != "1":
        work = args.bundle.resolve() if args.bundle else HERE / ".work"
        work.mkdir(exist_ok=True)
        runs = args.run_dir.resolve().parent if args.run_dir else HERE / "runs"
        runs.mkdir(exist_ok=True)
        env = os.environ
        env.update({"PICORV32_IN_OPENLANE": "1", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "2",
                    "_OPENLANE_MAX_CORES": "2", "DRT_THREADS": str(args.drt_threads),
                    "QT_QPA_PLATFORM": "offscreen", "PYTHONDONTWRITEBYTECODE": "1"})
        result = monitor([sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]], work,
                         f"physical-{args.run_tag}", args.timeout_hours * 3600, case_limit_mib=args.memory_mib,
                         guest_reserve_mib=224, disk_path=runs)
        write_json(work / f"physical-{args.run_tag}.json", result)
        print(json.dumps(result))
        return int(result["status"] != "PASS")

    classic = Flow.factory.get("Classic")
    if classic is None:
        raise RuntimeError("OpenLane 2 Classic flow is unavailable")
    replacements = {"Yosys.Synthesis": ExternalNetlist, "Yosys.JsonHeader": None,
                    "OpenROAD.IOPlacement": PinPlacement,
                    "OpenROAD.DetailedRouting": DetailedRouting,
                    "Magic.StreamOut": MagicStreamOut,
                    "Checker.YosysUnmappedCells": None, "Checker.YosysSynthChecks": None}
    for step in classic.Steps:
        if step.id.startswith("OpenROAD.STAMidPNR"):
            replacements[step.id] = type("CompatibleMidRouteTiming", (MidRouteTiming,), {"id": step.id})
    flow_type = classic.Substitute(replacements)
    cfg = str(HERE / "config.json")
    options = [f"EXTERNAL_NETLIST={HERE}/netlist/picorv32_{args.arm}.v", f"DRT_THREADS={args.drt_threads}"]
    if args.bundle:
        bundle = args.bundle.resolve()
        manifest = json.loads((bundle / "handoff.json").read_text())
        constraints = (bundle / "constraints.sdc").read_text(encoding="utf-8").splitlines()
        protection = re.compile(r"^if \{\[llength \[info commands set_dont_touch\]\]\} \{set_dont_touch \[get_cells \{([^{}]+)\}\]\}$")
        protected = list(manifest.get("protected", {})) or [m[1] for line in constraints if (m := protection.fullmatch(line))]
        physical_sdc = bundle / "openroad_pnr.sdc"
        physical_sdc.write_text("\n".join(line for line in constraints if not protection.fullmatch(line)) + "\n", encoding="utf-8")
        if protected:
            replacements["OpenROAD.GlobalPlacement"] = ProtectedGlobalPlacement
            flow_type = classic.Substitute(replacements)
        cfg = json.loads((HERE / "config.json").read_text())
        cfg.update(DESIGN_NAME=manifest["top"], CLOCK_PORT=manifest["clock"], CLOCK_PERIOD=manifest["period_ns"],
                   EXTERNAL_NETLIST=str(bundle / "synth_netlist.v"), VERILOG_FILES=[str(bundle / "source.v")],
                   PNR_SDC_FILE=str(physical_sdc), SIGNOFF_SDC_FILE=str(physical_sdc), RSZ_DONT_TOUCH_LIST=protected or None,
                   DRT_THREADS=args.drt_threads, KLAYOUT_DRC_THREADS=2)
        if manifest.get("import_def"):
            cfg["FP_DEF_TEMPLATE"] = str(bundle / "floorplan_hints.def")
        options = []
    flow = flow_type(cfg, pdk_root=str(args.pdk_root.resolve()), config_override_strings=options,
                     **({"design_dir": str(args.bundle.resolve())} if args.bundle else {}))
    run_options = {"_force_run_dir": str(args.run_dir.resolve())} if args.run_dir else {}
    with ThreadPoolExecutor(max_workers=2) as workers:
        set_tpe(workers)
        if resume:
            initial = State.loads((HERE / resume).read_text(encoding="utf-8"))
            if args.router_checkpoint:
                checkpoint = (HERE / args.router_checkpoint).resolve(strict=True)
                initial = State(initial, overrides={DesignFormat.ODB: ConfigPath(str(checkpoint))}, metrics=initial.metrics)
            flow.start(tag=args.run_tag, with_initial_state=initial, frm=args.from_step or PinPlacement.id, **run_options)
        else:
            flow.start(tag=args.run_tag, **run_options)
    return 0


if __name__ == "__main__":
    sys.exit(main())
