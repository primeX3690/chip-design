"""check.py -- DEF (subset) writer/parser, placement legality + routing checks, and an LVS-lite connectivity check that
re-reads the written DEF and compares it with the gate-level netlist (every cell pin on the right net)."""
from __future__ import annotations

import re
from typing import Dict, List, Set, Tuple

from evohdl.eda.liberty import Library
from evohdl.eda.netlist import Netlist
from evohdl.pd.design import PDesign
from evohdl.pd.route import RouteResult

DBU = 1000


def _esc(n: str) -> str:
    return re.sub(r"[^A-Za-z0-9_\[\]]", "_", n)


def write_def(d: PDesign, rt: RouteResult) -> str:
    t = d.tech
    su, ru = t.site_um, t.row_um
    L = [f"VERSION 5.8 ;", "DIVIDERCHAR \"/\" ;", "BUSBITCHARS \"[]\" ;", f"DESIGN {_esc(d.name)} ;",
         f"UNITS DISTANCE MICRONS {DBU} ;",
         f"DIEAREA ( 0 0 ) ( {int(d.core_w * su * DBU)} {int(d.core_rows * ru * DBU)} ) ;"]
    for r in range(d.core_rows):
        L.append(f"ROW ROW_{r} core 0 {int(r * ru * DBU)} {'N' if r % 2 == 0 else 'FS'} DO {d.core_w} BY 1 STEP {int(su * DBU)} 0 ;")
    L.append(f"COMPONENTS {d.ncells} ;")
    for i in range(d.ncells):
        L.append(f"  - {d.cell_names[i]} {d.cell_types[i]} + PLACED ( {int(d.x[i] * su * DBU)} {int(d.y[i] * ru * DBU)} ) "
                 f"{'N' if int(d.y[i]) % 2 == 0 else 'FS'} ;")
    L.append("END COMPONENTS")
    L.append(f"PINS {len(d.port_names)} ;")
    for i, n in enumerate(d.port_names):
        px, py = d.port_xy[i]
        L.append(f"  - {_esc(n)} + NET {_esc(n)} + DIRECTION {'INPUT' if d.port_dir[i] == 'in' else 'OUTPUT'} "
                 f"+ PLACED ( {int(px * su * DBU)} {int(py * su * DBU)} ) N ;")
    L.append("END PINS")
    L.append(f"NETS {len(d.nets)} ;")
    g = rt.g
    for net, pins in d.netpins.items():
        conns = " ".join(f"( {a} {b} )" if a != "PIN" else f"( PIN {_esc(b)} )" for a, b in pins)
        L.append(f"  - {_esc(net)} {conns}")
        segs = rt.paths.get(net, [])
        first = True
        for (a, b) in segs:
            if a[0] != b[0]:
                continue
            x1, y1 = int((a[1] + 0.5) * g * su * DBU), int((a[2] + 0.5) * g * su * DBU)
            x2, y2 = int((b[1] + 0.5) * g * su * DBU), int((b[2] + 0.5) * g * su * DBU)
            L.append(f"    {'+ ROUTED' if first else 'NEW'} {'met2' if a[0] == 0 else 'met3'} ( {x1} {y1} ) ( {x2} {y2} )")
            first = False
        L[-1] += " ;" if not L[-1].endswith(";") else ""
        if not segs:
            L[-1] += " ;"
    L.append("END NETS")
    L.append("END DESIGN")
    return "\n".join(L) + "\n"


def parse_def_connectivity(text: str) -> Tuple[Dict[str, str], Dict[str, Set[Tuple[str, str]]], Dict[str, Tuple[int, int]]]:
    """-> (components {inst: type}, nets {net: {(inst|PIN, pin)}}, placed {inst: (x,y) dbu})"""
    comps: Dict[str, str] = {}
    placed: Dict[str, Tuple[int, int]] = {}
    nets: Dict[str, Set[Tuple[str, str]]] = {}
    sec = None
    cur = None
    for line in text.splitlines():
        s = line.strip()
        m = re.match(r"(COMPONENTS|PINS|NETS)\b", s)
        if m:
            sec = m.group(1)
            continue
        if s.startswith("END ") and s.split()[1] in ("COMPONENTS", "PINS", "NETS"):
            sec = None
            continue
        if sec == "COMPONENTS" and s.startswith("- "):
            parts = s.split()
            comps[parts[1]] = parts[2]
            mm = re.search(r"PLACED \( (-?\d+) (-?\d+) \)", s)
            if mm:
                placed[parts[1]] = (int(mm.group(1)), int(mm.group(2)))
        elif sec == "NETS":
            if s.startswith("- "):
                cur = s.split()[1]
                nets[cur] = set(re.findall(r"\( (\S+) (\S+) \)", s.split("+ ROUTED")[0]))
            elif cur and ("ROUTED" in s or s.startswith("NEW")):
                pass
    return comps, nets, placed


def check_all(d: PDesign, rt: RouteResult, nl: Netlist, lib: Library, def_text: str) -> dict:
    out: Dict[str, object] = {}
    # ---- placement legality
    viol: List[str] = []
    occ: Dict[Tuple[int, int], int] = {}
    for i in range(d.ncells):
        r = d.y[i]
        if abs(r - round(r)) > 1e-9 or not (0 <= round(r) < d.core_rows):
            viol.append(f"{d.cell_names[i]}: not on a valid row ({r})")
            continue
        x0 = d.x[i]
        if abs(x0 - round(x0)) > 1e-9 or x0 < 0 or x0 + d.widths[i] > d.core_w:
            viol.append(f"{d.cell_names[i]}: off-site or outside core (x={x0}, w={d.widths[i]}, core_w={d.core_w})")
            continue
        for k in range(d.widths[i]):
            key = (int(round(x0)) + k, int(round(r)))
            if key in occ:
                viol.append(f"{d.cell_names[i]} overlaps {d.cell_names[occ[key]]} at site {key}")
                break
            occ[key] = i
    out["placement_violations"] = len(viol)
    # ---- routing
    out["route_overflow"] = rt.overflow
    out["route_failed_nets"] = len(rt.failed)
    opens = 0
    for net, refs in d.nets.items():
        pts = {(int(d.pin_xy(r)[0] // rt.g), int(d.pin_xy(r)[1] // rt.g)) for r in refs}
        pts = {(min(rt.gx - 1, max(0, x)), min(rt.gy - 1, max(0, y))) for x, y in pts}
        if len(pts) < 2:
            continue
        parent: Dict[Tuple[int, int, int], Tuple[int, int, int]] = {}

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a
        for a, b in rt.paths.get(net, []):
            parent.setdefault(a, a)
            parent.setdefault(b, b)
            parent[find(a)] = find(b)
        roots = set()
        missing = False
        for x, y in pts:
            n = (0, x, y) if (0, x, y) in parent else ((1, x, y) if (1, x, y) in parent else None)
            if n is None:
                missing = True
            else:
                roots.add(find(n))
        if missing or len(roots) > 1:
            opens += 1
    out["open_nets"] = opens
    # ---- LVS-lite from the DEF text
    comps, dnets, placed = parse_def_connectivity(def_text)
    lvs: List[str] = []
    want_comps = {c.name: c.type for c in nl.cells}
    if comps != want_comps:
        lvs.append("component list differs from netlist")
    exp: Dict[str, Set[Tuple[str, str]]] = {}
    for net, pins in d.netpins.items():
        exp[_esc(net)] = {(a, _esc(b) if a == "PIN" else b) for a, b in pins}
    # independent re-derivation from the netlist (not from d.netpins)
    ref: Dict[str, Set[Tuple[str, str]]] = {}
    for c in nl.cells:
        for p, net in c.pins.items():
            if p == "CLK" or net in ("1'b0", "1'b1"):
                continue
            n = nl.resolve(net) if lib.cells[c.type].pins[p].direction == "input" else net
            ref.setdefault(_esc(n), set()).add((c.name, p))
    for n in nl.inputs:
        if n != nl.clock:
            ref.setdefault(_esc(n), set()).add(("PIN", _esc(n)))
    for o in nl.outputs:
        n = nl.resolve(nl.aliases.get(o, o))
        if n not in ("1'b0", "1'b1"):
            ref.setdefault(_esc(n), set()).add(("PIN", _esc(o)))
    ref = {k: v for k, v in ref.items() if len(v) >= 2}
    if set(ref) != set(dnets):
        lvs.append(f"net set differs ({len(set(ref) ^ set(dnets))} nets)")
    else:
        bad = [k for k in ref if ref[k] != dnets[k]]
        if bad:
            lvs.append(f"{len(bad)} nets have different pin sets, e.g. {bad[0]}")
    out["lvs_mismatches"] = len(lvs)
    out["details"] = (viol[:5] + lvs[:5])
    out["clean"] = not (viol or lvs or rt.overflow or rt.failed or opens)
    return out
