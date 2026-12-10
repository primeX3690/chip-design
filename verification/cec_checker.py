"""Equivalence gate between a golden and a candidate design (Verilog or BLIF).

Engines:  yosys  equiv_make / equiv_simple / equiv_induct / equiv_status -assert   (Verilog)
          abc    cec                                                              (combinational; BLIF made by the in-repo elaborator for Verilog)
          native in-repo SAT miter (combinational) / latch-matched proof + BMC (sequential); counterexamples are re-simulated

PASS needs at least one engine to PROVE equivalence and none to refute it. Anything else is FAIL (counterexample or
interface mismatch) or UNKNOWN. UNKNOWN is NOT a pass: callers must not save such a netlist as verified.

    python -m verification.cec_checker gold.v candidate.v --top alu_basic
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from evohdl.eda.cec import bmc_equiv, combinational_equiv, sequential_equiv_matched
from evohdl.eda.elaborate import elaborate
from verification.blif import read_blif, write_blif

ROOT = Path(__file__).resolve().parent.parent
INVALID_LOG = ROOT / "logs" / "invalid_mutations.log"
PASS, FAIL, UNKNOWN = "PASS", "FAIL", "UNKNOWN"


@dataclass
class Verdict:
    status: str
    engine: str = ""
    detail: str = ""
    counterexample: Dict[str, int] = field(default_factory=dict)
    engines: Dict[str, str] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.status == PASS

    def to_dict(self) -> dict:
        return asdict(self)


def _load_aig(src: str, top: str, fmt: str):
    return read_blif(src) if fmt == "blif" else elaborate(src, top)


def _native(gold: str, cand: str, top: str, fmt: str, conflicts: int, bmc_depth: int) -> Verdict:
    return verify_aigs(_load_aig(gold, top, fmt), _load_aig(cand, top, fmt), conflicts, bmc_depth)


def verify_aigs(a, b, conflicts: int = 200000, bmc_depth: int = 12) -> Verdict:
    """The native engine on two already-built AIGs."""
    for what, x, y in (("input", a.inputs, b.inputs), ("output", a.outputs, b.outputs)):
        if sorted(n for n, _ in x) != sorted(n for n, _ in y):
            return Verdict(FAIL, "native", f"{what} port mismatch")
    if not a.latches and not b.latches:
        r = combinational_equiv(a, b, conflicts)
        status = {"EQUIVALENT": PASS, "NOT_EQUIVALENT": FAIL}.get(r.status, UNKNOWN)
        return Verdict(status, "native", r.method or r.reason, dict(r.counterexample))
    r = sequential_equiv_matched(a, b, conflicts)
    if r.status == "EQUIVALENT":
        return Verdict(PASS, "native", "latch-matched proof (assumes identical state encoding)")
    # a latch-matched mismatch can be a mere re-encoding; only a trace from reset refutes equivalence
    bm = bmc_equiv(a, b, bmc_depth, conflicts)
    if bm.status == "NOT_EQUIVALENT":
        return Verdict(FAIL, "native", f"counterexample within {bmc_depth} cycles of reset", dict(bm.counterexample))
    return Verdict(UNKNOWN, "native", f"sequential: no unbounded proof (bounded check depth {bmc_depth} only)")


def _run(cmd: List[str], timeout: float):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def yosys_script(gold: Path, cand: Path, top: str, gate_models: Optional[Path] = None) -> str:
    models = f"read_verilog {gate_models}\n" if gate_models else ""
    return (f"read_verilog -sv {gold}\nhierarchy -check -top {top}\nproc; flatten; memory; opt_clean\ndesign -stash gold\n"
            f"{models}read_verilog -sv {cand}\nhierarchy -check -top {top}\nproc; flatten; memory; opt_clean\ndesign -stash gate\n"
            f"design -copy-from gold -as gold {top}\ndesign -copy-from gate -as gate {top}\n"
            "equiv_make gold gate equiv\nhierarchy -top equiv\nequiv_simple -seq 5\nequiv_induct -seq 5\nequiv_status -assert\n")


def _yosys(gold: str, cand: str, top: str, timeout: float, binary: str, gate_models: str) -> Verdict:
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "gold.v").write_text(gold)
        (d / "cand.v").write_text(cand)
        models = None
        if gate_models:
            models = d / "cells.v"
            models.write_text(gate_models)
        (d / "s.ys").write_text(yosys_script(d / "gold.v", d / "cand.v", top, models))
        r = _run([binary, "-q", "-s", str(d / "s.ys")], timeout)
    if r.returncode == 0:
        return Verdict(PASS, "yosys", "equiv_status -assert succeeded")
    # unproven $equiv cells are not a counterexample, so Yosys alone never produces FAIL here
    return Verdict(UNKNOWN, "yosys", (r.stderr or r.stdout)[-400:])


def _abc(gold: str, cand: str, top: str, fmt: str, timeout: float, binary: str) -> Verdict:
    a, b = _load_aig(gold, top, fmt), _load_aig(cand, top, fmt)
    if a.latches or b.latches:
        return Verdict(UNKNOWN, "abc", "cec is combinational only")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "a.blif").write_text(gold if fmt == "blif" else write_blif(a, top))
        (d / "b.blif").write_text(cand if fmt == "blif" else write_blif(b, top))
        r = _run([binary, "-c", f"cec -T {math.ceil(timeout)} {d / 'a.blif'} {d / 'b.blif'}"], timeout)
    if "Networks are NOT EQUIVALENT" in r.stdout:
        return Verdict(FAIL, "abc", r.stdout[-400:])
    if "Networks are equivalent" in r.stdout:
        return Verdict(PASS, "abc", "cec")
    return Verdict(UNKNOWN, "abc", (r.stdout + r.stderr)[-400:])


def verify_equivalence(golden: str, candidate: str, top: str, fmt: str = "verilog",
                       engines=("native", "yosys", "abc"), timeout: float = 120.0, yosys_bin: str = "yosys",
                       conflicts: int = 200000, bmc_depth: int = 12, gate_models: str = "") -> Verdict:
    """`golden` / `candidate` are SOURCE TEXTS. `gate_models` is Verilog for library cells used by the candidate (Yosys only)."""
    abc_bin = shutil.which("yosys-abc") or shutil.which("abc")
    results: Dict[str, Verdict] = {}
    for eng in engines:
        try:
            if eng == "native":
                results[eng] = _native(golden, candidate, top, fmt, conflicts, bmc_depth)
            elif eng == "yosys":
                if fmt != "verilog" or not shutil.which(yosys_bin):
                    continue
                results[eng] = _yosys(golden, candidate, top, timeout, yosys_bin, gate_models)
            elif eng == "abc":
                if not abc_bin:
                    continue
                results[eng] = _abc(golden, candidate, top, fmt, timeout, abc_bin)
            else:
                raise KeyError(f"unknown engine {eng}")
        except KeyError:
            raise
        except Exception as exc:  # unsupported construct, timeout, crashed tool: never a pass
            results[eng] = Verdict(UNKNOWN, eng, f"{type(exc).__name__}: {exc}"[:400])
        if results[eng].status == FAIL:
            break
    summary = {k: v.status for k, v in results.items()}
    for wanted in (FAIL, PASS, UNKNOWN):
        for v in results.values():
            if v.status == wanted:
                v.engines = summary
                return v
    return Verdict(UNKNOWN, "", "no equivalence engine available")


def log_invalid(verdict: Verdict, top: str, candidate: str, context: str = "", path: Optional[Path] = None) -> None:
    import hashlib
    path = Path(path or INVALID_LOG)
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "top": top, "context": context,
           "candidate_sha256": hashlib.sha256(candidate.encode()).hexdigest(), **verdict.to_dict()}
    with path.open("a") as f:
        f.write(json.dumps(rec) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("golden")
    ap.add_argument("candidate")
    ap.add_argument("--top", required=True)
    a = ap.parse_args(argv)
    fmt = "blif" if a.golden.endswith(".blif") else "verilog"
    v = verify_equivalence(Path(a.golden).read_text(), Path(a.candidate).read_text(), a.top, fmt=fmt)
    print(json.dumps(v.to_dict(), indent=1))
    return {PASS: 0, FAIL: 1}.get(v.status, 2)


if __name__ == "__main__":
    sys.exit(main())
