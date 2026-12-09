"""
synth_cmd.py -- `synth` (drop-in netlist producer for P&R flows) and `ask` (deterministic natural-language constraint layer).

`ask` is NOT an LLM: it is a small rule-based parser (English / Hinglish / Devanagari keywords) that extracts a design, a timing
budget and an area budget from a sentence, then runs the real flow in several operating points (area, timing-budget Pareto,
fastest), verifies every result, and returns the smallest netlist that meets both budgets -- or says plainly which budget cannot be
met and by how much. No generated code, no guessing: every number it reports is measured.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, List, Optional

from evohdl.eda.flow import run_flow_rtl


def parse_request(text: str, suite_names: List[str]) -> Dict[str, object]:
    t = text.replace("µ", "u").replace("²", "2").replace("μ", "u")
    low = t.lower()
    out: Dict[str, object] = {"period_ns": None, "area_um2": None, "design": None, "file": None, "prefer": None}
    m = re.search(r"(\d+(?:\.\d+)?)\s*(ns|nanosec\w*|ps|picosec\w*)\b", low)
    if m:
        v = float(m.group(1))
        out["period_ns"] = v / 1000.0 if m.group(2).startswith("p") else v
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:um\s*\^?2|sq\.?\s*u?m|square\s*micron\w*|micron\w*)", low)
    if m:
        out["area_um2"] = float(m.group(1))
    else:
        m = re.search(r"area[^0-9]{0,30}(\d+(?:\.\d+)?)", low)
        if m:
            out["area_um2"] = float(m.group(1))
    m = re.search(r"([\w./-]+\.s?v)\b", t)
    if m and Path(m.group(1)).exists():
        out["file"] = m.group(1)
    for n in sorted(suite_names, key=len, reverse=True):
        if re.search(r"(?<![A-Za-z0-9_])" + re.escape(n.lower()) + r"(?![A-Za-z0-9_])", low):
            out["design"] = n
            break
    if re.search(r"\b(tez|fast|faster|speed|तेज़|तेज)\b", low) and out["period_ns"] is None:
        out["prefer"] = "fast"
    if re.search(r"\b(chhota|chota|small|smallest|min(?:imum)? area|छोटा)\b", low) and out["area_um2"] is None:
        out["prefer"] = "area"
    return out


def solve(rtl_text: str, top: str, lib, period_ns: Optional[float], area_um2: Optional[float], prefer: Optional[str] = None,
          jobs: int = 1, wire_model: str = "liberty") -> dict:
    """Run area / budgeted-delay / fastest operating points; return all candidates and the verdict."""
    cands = []

    def add(tag, **kw):
        r = run_flow_rtl(rtl_text, top, lib, wire_model=wire_model, jobs=jobs, **kw)
        cands.append({"mode": tag, "area": r["area"], "min_period": r["min_period"], "verified": r["verified"], "netlist": r["netlist"]})

    add("area", objective="area", period=period_ns or 5.0)
    if period_ns is not None or prefer == "fast":
        add("timing-budget", objective="delay", period=period_ns or 5.0, target_period=period_ns)
        add("fastest", objective="delay", period=period_ns or 5.0)
    ok = [c for c in cands if c["verified"] != "NOT_EQUIVALENT"
          and (period_ns is None or c["min_period"] <= period_ns) and (area_um2 is None or c["area"] <= area_um2)]
    best = min(ok, key=lambda c: (c["area"], c["min_period"])) if ok else None
    verdict = {"met": best is not None, "chosen": best["mode"] if best else None}
    if not best:
        fastest = min(cands, key=lambda c: c["min_period"]); smallest = min(cands, key=lambda c: c["area"])
        verdict["reason"] = []
        if period_ns is not None and fastest["min_period"] > period_ns:
            verdict["reason"].append(f"timing {period_ns} ns not reachable: fastest netlist is {fastest['min_period']:.3f} ns")
        if area_um2 is not None and smallest["area"] > area_um2:
            verdict["reason"].append(f"area {area_um2} um2 not reachable: smallest netlist is {smallest['area']:.1f} um2")
        if not verdict["reason"]:
            verdict["reason"].append("each budget is reachable alone, but not together (the fastest netlist is too large, the smallest too slow)")
        verdict["closest"] = {"fastest": (fastest["area"], fastest["min_period"]), "smallest": (smallest["area"], smallest["min_period"])}
    return {"candidates": cands, "verdict": verdict, "best": best}


def cmd_ask(a, lib):
    suite = json.loads((Path(__file__).resolve().parents[2] / "benchmarks" / "suite.json").read_text())["benchmarks"]
    by = {b["name"]: b for b in suite}
    req = parse_request(a.request, list(by))
    if req["file"]:
        path, top = Path(req["file"]), a.top or Path(req["file"]).stem
        text = path.read_text()
    elif req["design"]:
        b = by[req["design"]]
        text = "\n".join((Path(__file__).resolve().parents[2] / f).read_text() for f in b["files"]); top = b["top"]
    else:
        print("could not find a design name or a .v file in the request"); return 2
    print(f"parsed: design={req['design'] or req['file']} period<={req['period_ns']} ns area<={req['area_um2']} um2 prefer={req['prefer']}")
    res = solve(text, top, lib, req["period_ns"], req["area_um2"], req["prefer"], jobs=getattr(a, "jobs", 1))
    for c in res["candidates"]:
        print(f"  {c['mode']:<14} area {c['area']:>9.1f} um2   min period {c['min_period']:.3f} ns   verified={c['verified']}")
    v = res["verdict"]
    if v["met"]:
        print(f"MET: chose '{v['chosen']}' (smallest area that meets the budgets)")
        if a.out:
            Path(a.out).write_text(res["best"]["netlist"].to_verilog(lib)); print("wrote", a.out)
        return 0
    print("NOT MET: " + "; ".join(v["reason"]))
    return 1
