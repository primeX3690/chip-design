"""Framework-independent job logic: validate input, optimise, prove equivalence, report PPA estimates."""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from evohdl.eda.elaborate import elaborate
from evohdl.eda.flow import run_flow
from evohdl.eda.liberty import load_liberty
from evohdl.eda.sta import Constraints, analyze, estimate_power
from verification.blif import read_blif, write_blif
from verification.cec_checker import log_invalid, verify_aigs, verify_equivalence

ROOT = Path(__file__).resolve().parent.parent
LIB = ROOT / "libs" / "sky130_hd_usable.lib"
MAX_BYTES = 2_000_000
MAX_ANDS = 200_000
FORMATS = ("verilog", "blif")


class BadInput(ValueError):
    pass


def validate(netlist: str, top: str, fmt: str) -> None:
    if fmt not in FORMATS:
        raise BadInput(f"format must be one of {FORMATS}")
    if not netlist.strip() or len(netlist.encode()) > MAX_BYTES:
        raise BadInput(f"netlist must be non-empty and at most {MAX_BYTES} bytes")
    if not re.fullmatch(r"[A-Za-z_]\w{0,127}", top):          # `top` reaches tool scripts
        raise BadInput("invalid top module name")
    if re.search(r"`\s*include|\$readmem|\$fopen|\$system", netlist):
        raise BadInput("file or system access constructs are not accepted")


@lru_cache(maxsize=1)
def _lib():
    return load_liberty(str(LIB))


def verify_job(golden: str, candidate: str, top: str, fmt: str = "verilog") -> dict:
    validate(golden, top, fmt)
    validate(candidate, top, fmt)
    return verify_equivalence(golden, candidate, top, fmt=fmt).to_dict()


def optimize_job(netlist: str, top: str, fmt: str = "verilog", effort: int = 2, period_ns: float = 10.0) -> dict:
    validate(netlist, top, fmt)
    gold = (read_blif(netlist) if fmt == "blif" else elaborate(netlist, top)).cleanup()
    if gold.num_ands() > MAX_ANDS:
        raise BadInput(f"design too large for the service ({gold.num_ands()} > {MAX_ANDS} AND nodes)")
    lib = _lib()
    res = run_flow(gold, lib, name=top, effort=max(0, min(int(effort), 3)), period=period_ns)
    nl = res["netlist"]
    v = verify_aigs(gold, nl.to_aig(lib))
    if not v.passed:                                            # never hand out an unproven netlist
        log_invalid(v, top, netlist, context="api")
        return {"verified": False, "cec": v.to_dict(), "netlist": None, "ppa": None}
    cons = Constraints(period=period_ns, clock_port=nl.clock)
    sta = analyze(nl, lib, cons)
    out = {"verified": True, "cec": v.to_dict(), "netlist": nl.to_verilog(lib), "netlist_format": "verilog (sky130 gates)",
           "ppa": {"cells": len(nl.cells), "area_um2": round(nl.area(lib), 3), "wns_ns": round(sta.wns, 5),
                   "min_period_ns": round(sta.min_period, 5),
                   "power_uw": round(estimate_power(nl, lib, cons)["total_uW"], 4),
                   "basis": "in-repo pre-layout estimate, not OpenSTA / post-route"},
           "ands": {"input": gold.num_ands(), "optimized": res["ands_after"]}}
    if fmt == "blif":
        opt = res["opt_aig"]
        if verify_aigs(gold, opt).passed:
            out["blif"] = write_blif(opt, top)
    return out


TASKS = {"optimize": optimize_job, "verify": verify_job}


def run_task(kind: str, kwargs: dict) -> dict:
    return TASKS[kind](**kwargs)
