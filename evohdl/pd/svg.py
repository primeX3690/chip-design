"""svg.py -- dependency-free SVG plot of a placed (and optionally routed) design."""
from __future__ import annotations

import hashlib

from evohdl.pd.design import PDesign
from evohdl.pd.route import RouteResult


def to_svg(d: PDesign, rt: RouteResult | None = None, px: float = 8.0) -> str:
    W, H = d.core_w * px, d.core_h * px
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-20 -20 {W + 40} {H + 40}" width="{min(1200, W + 40)}">',
           f'<rect x="0" y="0" width="{W}" height="{H}" fill="#fafafa" stroke="#333"/>']
    for r in range(d.core_rows):
        out.append(f'<line x1="0" x2="{W}" y1="{r * d.ysc * px}" y2="{r * d.ysc * px}" stroke="#ddd" stroke-width="0.5"/>')
    for i in range(d.ncells):
        h = int(hashlib.md5(d.cell_types[i].encode()).hexdigest()[:4], 16) % 360
        out.append(f'<rect x="{d.x[i] * px:.1f}" y="{d.y[i] * d.ysc * px:.1f}" width="{d.widths[i] * px:.1f}" height="{d.ysc * px:.1f}" '
                   f'fill="hsl({h},55%,72%)" stroke="#666" stroke-width="0.4"/>')
    if rt:
        g = rt.g * px
        for segs in rt.paths.values():
            for a, b in segs:
                if a[0] != b[0]:
                    continue
                col = "#d33" if a[0] == 0 else "#36c"
                out.append(f'<line x1="{(a[1] + .5) * g:.1f}" y1="{(a[2] + .5) * g:.1f}" x2="{(b[1] + .5) * g:.1f}" y2="{(b[2] + .5) * g:.1f}" '
                           f'stroke="{col}" stroke-width="0.6" opacity="0.5"/>')
    for i, (x, y) in enumerate(d.port_xy):
        out.append(f'<circle cx="{x * px}" cy="{y * px}" r="3" fill="{"#0a0" if d.port_dir[i] == "in" else "#c60"}"/>')
    out.append("</svg>")
    return "\n".join(out)
