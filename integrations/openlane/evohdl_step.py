"""
OpenLane 2 custom step: replaces `Yosys.Synthesis` with the EvoHDL native synthesis (same inputs/outputs: RTL in, gate netlist out).

STATUS: written against the documented OpenLane 2 Step API; NOT executed inside an OpenLane run by the author (no Docker/OpenLane in the
build sandbox). The synthesis engine behind it (`python -m evohdl.eda synth`) is tested; the glue below is the part to try first.

Use (design config.json):
    {
      "meta": {"version": 2, "flow": "Classic", "substituting_steps": {"Yosys.Synthesis": "EvoHDL.Synthesis"}},
      "EVOHDL_PLUGIN": "/path/to/chip-design-main/integrations/openlane/evohdl_step.py",
      "EVOHDL_OBJECTIVE": "area", "EVOHDL_TARGET_PERIOD": null
    }
and run `PYTHONPATH=/path/to/chip-design-main openlane config.json` (or `openlane --flow Classic ...` with the plugin imported).
"""
import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import List, Optional, Tuple

from openlane.config import Variable
from openlane.state import DesignFormat, State
from openlane.steps import MetricsUpdate, Step, StepError, ViewsUpdate


@Step.factory.register()
class EvoHDLSynthesis(Step):
    id = "EvoHDL.Synthesis"
    name = "EvoHDL Synthesis"
    inputs = []
    outputs = [DesignFormat.NETLIST]

    config_vars = [
        Variable("EVOHDL_OBJECTIVE", str, "area or delay (delay = timing-budget Pareto when EVOHDL_TARGET_PERIOD is set)", default="area"),
        Variable("EVOHDL_TARGET_PERIOD", Optional[Decimal], "Timing budget in ns (defaults to CLOCK_PERIOD in delay mode)", default=None),
        Variable("EVOHDL_JOBS", int, "Process-parallel start structures", default=1),
        Variable("EVOHDL_LEC", bool, "Also prove netlist == RTL with Yosys equiv", default=True),
    ]

    def run(self, state_in: State, **kwargs) -> Tuple[ViewsUpdate, MetricsUpdate]:
        out_dir = Path(self.step_dir)
        netlist = out_dir / f"{self.config['DESIGN_NAME']}.nl.v"
        report = out_dir / "evohdl_report.json"
        lib = str(self.config["LIB"]["*"][0]) if isinstance(self.config.get("LIB"), dict) else str(self.config["LIB"])
        rtl = " ".join(str(f) for f in self.config["VERILOG_FILES"])
        if len(self.config["VERILOG_FILES"]) != 1:
            raise StepError("EvoHDL.Synthesis currently takes ONE Verilog file; concatenate or flatten first")
        period = float(self.config["CLOCK_PERIOD"])
        cmd = [sys.executable, "-m", "evohdl.eda", "synth", rtl, "--top", self.config["DESIGN_NAME"], "--lib", lib, "--out", str(netlist),
               "--report", str(report), "--objective", self.config["EVOHDL_OBJECTIVE"], "--period", str(period),
               "--jobs", str(self.config["EVOHDL_JOBS"])]
        if self.config["EVOHDL_TARGET_PERIOD"] is not None:
            cmd += ["--target-period", str(self.config["EVOHDL_TARGET_PERIOD"])]
        if self.config["EVOHDL_LEC"]:
            cmd += ["--lec"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        (out_dir / "evohdl.log").write_text(r.stdout + r.stderr)
        if r.returncode != 0:
            raise StepError(f"EvoHDL synthesis failed or produced a non-equivalent netlist (see {out_dir}/evohdl.log)")
        rep = json.loads(report.read_text())
        return {DesignFormat.NETLIST: netlist}, {"design__instance__count": rep["cells"], "design__instance__area": rep["area_um2"]}
