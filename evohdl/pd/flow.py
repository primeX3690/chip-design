"""flow.py -- RTL -> verified gate netlist -> placement -> global routing -> parasitics -> STA, all native."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

from evohdl.eda.elaborate import elaborate
from evohdl.eda.flow import run_flow, run_flow_rtl
from evohdl.eda.liberty import load_liberty
from evohdl.eda.sta import Constraints, analyze, estimate_power, parse_sdc
from evohdl.pd.check import check_all, write_def
from evohdl.pd.design import build
from evohdl.pd.extract import extract
from evohdl.pd.place import place
from evohdl.pd.route import route
from evohdl.pd.svg import to_svg
from evohdl.pd.tech import Tech


SKY130_DONT_USE = ["*lpflow*", "*probe*", "*macro*", "*dly*", "*sdf*", "*sed*", "*ebuf*", "*einv*", "*clkbuf*", "*clkinv*", "*bufbuf*", "*tap*", "*fill*", "*diode*", "*decap*"]


def run_pnr(rtl_path: str, top: Optional[str], lib_path: str, out_dir: str, tech: Optional[Tech] = None,
            period: float = 2.0, effort: int = 2, objective: str = "area", sdc: Optional[str] = None,
            seed: int = 1, log=print, dont_use=None) -> dict:
    tech = tech or Tech()
    top = top or Path(rtl_path).stem
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    lib = load_liberty(lib_path)
    if dont_use is None and "sky130" in lib.name:
        dont_use = SKY130_DONT_USE
    if dont_use:
        lib = lib.without(dont_use)
    t0 = time.time()
    r = run_flow_rtl(Path(rtl_path).read_text(), top, lib, effort=effort, objective=objective, period=period,
                     sdc_text=Path(sdc).read_text() if sdc else None)
    nl = r["netlist"]
    log(f"synth: {len(nl.cells)} cells, area {r['area']}, verified={r['verified']} ({r['verify_opt_method']}/{r['verify_map_method']})")
    d = build(nl, lib, tech)
    pl = place(d, seed=seed, log=log)
    rt = route(d, log=log)
    par = extract(d, rt, nl, lib)
    cons = parse_sdc(Path(sdc).read_text(), nl) if sdc else Constraints(period=period, clock_port=nl.clock)
    ideal = analyze(nl, lib, cons)
    post = analyze(nl, lib, cons, par)
    deftxt = write_def(d, rt)
    chk = check_all(d, rt, nl, lib, deftxt)
    wl_um = sum(rt.net_len_vias(n)[0] for n in rt.paths) * rt.g * tech.site_um
    vias = sum(rt.net_len_vias(n)[1] for n in rt.paths)
    (out / f"{top}.def").write_text(deftxt)
    (out / f"{top}_netlist.v").write_text(nl.to_verilog(lib))
    (out / f"{top}.svg").write_text(to_svg(d, rt))
    rep = {"design": top, "synthesis": {k: r[k] for k in ("cells", "area", "flops", "ands_before", "ands_after", "verified",
                                                         "verify_opt", "verify_opt_method", "verify_map", "verify_map_method")},
           "tech": tech.dump(), "placement": pl,
           "routing": {"gcells": (rt.gx, rt.gy), "nets": len(d.nets), "routed": len(rt.paths), "failed": len(rt.failed),
                       "overflow": rt.overflow, "iterations": rt.iterations, "wirelength_um": round(wl_um, 1), "vias": vias},
           "timing": {"period": period, "wns_ideal": round(ideal.wns, 4), "wns_post_route": round(post.wns, 4),
                      "min_period_ideal": round(ideal.min_period, 4), "min_period_post_route": round(post.min_period, 4),
                      "total_wire_cap_pF": round(sum(c for c, _ in par.values()), 4),
                      "worst_wire_delay_ns": round(max((w for _, w in par.values()), default=0.0), 5)},
           "checks": chk, "seconds": round(time.time() - t0, 2),
           "limits": ["global routing only (no track assignment / foundry DRC)", "pins at cell centres",
                      "generic tech parameters unless --tech is given", "ideal clock network (no CTS)",
                      "lumped Elmore wire delay (pessimistic on high fanout)"]}
    (out / f"{top}_report.json").write_text(json.dumps(rep, indent=2))
    return rep
