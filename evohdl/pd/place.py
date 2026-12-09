"""place.py -- analytic global placement (quadratic wirelength + look-ahead spreading, SimPL-style),
row legalization, and detailed placement (HPWL-driven swaps / local shifts). numpy only.

Net model: weighted clique for nets with <= 3 pins, otherwise a star (virtual node per net). Linear systems are solved
by conjugate gradient on an edge list (no scipy). Fixed IO pads anchor the system.
"""
from __future__ import annotations

import math
import random
from typing import Dict, List, Tuple

import numpy as np

from evohdl.pd.design import PDesign


def _build_edges(d: PDesign):
    """-> (n_nodes, edges(i,j,w)) where nodes = cells + star nodes; fixed pads are handled as anchors."""
    n = d.ncells
    star = n
    edges: List[Tuple[int, int, float]] = []
    anchors: List[Tuple[int, float, float, float]] = []      # (node, w, ax, ay)
    for pins in d.nets.values():
        k = len(pins)
        cells = [i for kind, i in pins if kind == "c"]
        pads = [i for kind, i in pins if kind == "p"]
        if k <= 3:
            w = 1.0 / (k - 1)
            for a in range(k):
                for b in range(a + 1, k):
                    pa, pb = pins[a], pins[b]
                    if pa[0] == "c" and pb[0] == "c":
                        edges.append((pa[1], pb[1], w))
                    elif pa[0] == "c":
                        px, py = d.port_xy[pb[1]]
                        anchors.append((pa[1], w, px, py))
                    elif pb[0] == "c":
                        px, py = d.port_xy[pa[1]]
                        anchors.append((pb[1], w, px, py))
        else:
            w = k / (k - 1.0) / (k - 1.0) * 2.0
            s = star
            star += 1
            for c in cells:
                edges.append((c, s, w))
            for p in pads:
                px, py = d.port_xy[p]
                anchors.append((s, w, px, py))
    return star, edges, anchors


def _solve(nn, edges, anchors, extra, bx, by, x0, y0, iters=300):
    """Solve (L + diag(anchor weights)) x = rhs for both axes with CG. extra: [(node,w,tx,ty)] pseudo anchors."""
    ei = np.array([e[0] for e in edges], dtype=np.int64)
    ej = np.array([e[1] for e in edges], dtype=np.int64)
    ew = np.array([e[2] for e in edges], dtype=float)
    diag = np.full(nn, 1e-6)
    rx = np.zeros(nn)
    ry = np.zeros(nn)
    if len(ew):
        diag += np.bincount(ei, ew, nn) + np.bincount(ej, ew, nn)
    for node, w, ax, ay in list(anchors) + list(extra):
        diag[node] += w
        rx[node] += w * ax
        ry[node] += w * ay

    def mv(v):
        out = diag * v
        if len(ew):
            out -= np.bincount(ei, ew * v[ej], nn)
            out -= np.bincount(ej, ew * v[ei], nn)
        return out

    def cg(b, x):
        r = b - mv(x)
        p = r.copy()
        rs = r @ r
        for _ in range(iters):
            if rs < 1e-12:
                break
            Ap = mv(p)
            al = rs / max(1e-30, p @ Ap)
            x = x + al * p
            r = r - al * Ap
            rn = r @ r
            p = r + (rn / rs) * p
            rs = rn
        return x

    return cg(rx, x0), cg(ry, y0)


def _spread(d: PDesign, px: np.ndarray, py: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Look-ahead legalization: recursive area bisection of the cell set into the core, preserving relative order."""
    n = d.ncells
    w = np.array(d.widths, dtype=float)
    tx, ty = np.zeros(n), np.zeros(n)

    def rec(idx, x0, y0, x1, y1):
        if len(idx) == 0:
            return
        if len(idx) == 1 or (x1 - x0) < 1.0 and (y1 - y0) < 1.0:
            for i in idx:
                tx[i], ty[i] = (x0 + x1) / 2, (y0 + y1) / 2
            return
        horizontal_cut = (x1 - x0) >= (y1 - y0) * 1.0   # cut the longer side
        key = px if horizontal_cut else py
        order = sorted(idx, key=lambda i: key[i])
        tot = w[order].sum()
        acc, cut = 0.0, 1
        for t, i in enumerate(order):
            acc += w[i]
            if acc >= tot / 2:
                cut = max(1, min(len(order) - 1, t + 1))
                break
        a, b = order[:cut], order[cut:]
        fa = w[a].sum() / tot
        if horizontal_cut:
            xm = x0 + (x1 - x0) * fa
            rec(a, x0, y0, xm, y1)
            rec(b, xm, y0, x1, y1)
        else:
            ym = y0 + (y1 - y0) * fa
            rec(a, x0, y0, x1, ym)
            rec(b, x0, ym, x1, y1)

    rec(list(range(n)), 0.0, 0.0, float(d.core_w), float(d.core_h))
    return tx, ty


def global_place(d: PDesign, iters: int = 12, seed: int = 1, log=None) -> float:
    n = d.ncells
    if n == 0:
        return 0.0
    nn, edges, anchors = _build_edges(d)
    x = np.full(nn, d.core_w / 2.0)
    y = np.full(nn, d.core_h / 2.0)
    rng = np.random.default_rng(seed)
    x += rng.normal(0, 0.01, nn)
    y += rng.normal(0, 0.01, nn)
    x, y = _solve(nn, edges, anchors, [], None, None, x, y)
    for it in range(iters):
        px, py = x[:n].copy(), y[:n].copy()
        tx, ty = _spread(d, px, py)
        wa = 0.02 * (1.6 ** it)                       # pseudo-anchor weight grows each round
        extra = [(i, wa, tx[i], ty[i]) for i in range(n)]
        x, y = _solve(nn, edges, anchors, extra, None, None, x, y)
        d.x = [float(v) for v in x[:n] - np.array(d.widths) / 2.0]
        d.y = [float(v) / d.ysc - 0.5 for v in y[:n]]
        if log:
            log(f"  global iter {it + 1}/{iters}  HPWL(unlegal)={_hpwl_float(d):.1f}")
    return _hpwl_float(d)


def _hpwl_float(d: PDesign) -> float:
    return d.hpwl()


def legalize(d: PDesign) -> None:
    """Row legalization: assign cells to rows (balancing row fill), then pack each row left-to-right at the closest
    non-overlapping position to the global-placement x (Abacus-style cluster collapse)."""
    n, R, W = d.ncells, d.core_rows, d.core_w
    fill = [0] * R
    rows: List[List[int]] = [[] for _ in range(R)]
    order = sorted(range(n), key=lambda i: (d.y[i], d.x[i]))
    cap = W
    for i in order:
        want = min(R - 1, max(0, int(round(d.y[i]))))
        best, bc = None, None
        for dr in range(R):
            for r in {want - dr, want + dr}:
                if 0 <= r < R and fill[r] + d.widths[i] <= cap:
                    c = abs(r - d.y[i]) + 0.02 * fill[r] / max(1, cap)
                    if bc is None or c < bc:
                        best, bc = r, c
            if best is not None and dr >= 2:
                break
        if best is None:                                  # core too small: grow it (never silently overlap)
            d.core_w += max(d.widths) + 1
            return legalize(d)
        rows[best].append(i)
        fill[best] += d.widths[i]
    for r in range(R):
        cells = sorted(rows[r], key=lambda i: d.x[i])
        clusters: List[List] = []                          # [start_x, total_w, sum_target, count, members]
        for i in cells:
            w = d.widths[i]
            clusters.append([d.x[i], w, d.x[i], 1, [i]])
            while True:
                c = clusters[-1]
                c[0] = min(max(0.0, c[2] / c[3] - 0), W - c[1])
                if len(clusters) > 1:
                    p = clusters[-2]
                    p[0] = min(max(0.0, p[2] / p[3]), W - p[1])
                    if p[0] + p[1] > c[0] + 1e-9:
                        # merge c into p
                        off = p[1]
                        p[2] += c[2] - off * c[3]
                        p[1] += c[1]
                        p[3] += c[3]
                        p[4] += c[4]
                        clusters.pop()
                        continue
                break
        for c in clusters:
            x0 = int(round(min(max(0.0, c[2] / c[3]), W - c[1])))
            for i in c[4]:
                d.x[i] = float(x0)
                d.y[i] = r
                x0 += d.widths[i]
        # integer fix-up: remove rounding overlaps left-to-right, then pull back from the right edge
        ordr = sorted(rows[r], key=lambda i: d.x[i])
        cur = 0
        for i in ordr:
            d.x[i] = float(max(d.x[i], cur))
            cur = int(d.x[i] + d.widths[i])
        right = W
        for i in reversed(ordr):
            if d.x[i] + d.widths[i] > right:
                d.x[i] = float(right - d.widths[i])
            right = int(d.x[i])
    # clamp core if any integer drift pushed something out
    mx = max((d.x[i] + d.widths[i] for i in range(n)), default=0)
    if mx > d.core_w:
        d.core_w = int(math.ceil(mx))


def _cell_nets(d: PDesign) -> List[List[str]]:
    cn: List[List[str]] = [[] for _ in range(d.ncells)]
    for name, pins in d.nets.items():
        for kind, i in pins:
            if kind == "c":
                cn[i].append(name)
    return cn


def _net_hpwl(d: PDesign, name: str) -> float:
    pins = d.nets[name]
    xs, ys = zip(*(d.pin_xy(p) for p in pins))
    return (max(xs) - min(xs)) + (max(ys) - min(ys))


def detail_place(d: PDesign, passes: int = 3, seed: int = 1, log=None) -> float:
    """Swap same-width cells (in any rows) when it reduces HPWL; try shifting a cell into free space in its row."""
    rng = random.Random(seed)
    cn = _cell_nets(d)
    n = d.ncells
    for ps in range(passes):
        improved = 0
        order = list(range(n))
        rng.shuffle(order)
        by_w: Dict[int, List[int]] = {}
        for i in range(n):
            by_w.setdefault(d.widths[i], []).append(i)
        for i in order:
            cands = by_w[d.widths[i]]
            # candidates: same-width cells nearest to the centroid of i's nets
            nets_i = cn[i]
            if not nets_i:
                continue
            cx = cy = 0.0
            cnt = 0
            for nm in nets_i:
                for p in d.nets[nm]:
                    if p != ("c", i):
                        px, py = d.pin_xy(p)
                        cx += px
                        cy += py
                        cnt += 1
            if cnt == 0:
                continue
            cx /= cnt
            cy /= cnt
            near = sorted(cands, key=lambda j: abs(d.x[j] + d.widths[j] / 2 - cx) + abs((d.y[j] + 0.5) * d.ysc - cy))[:6]
            for j in near:
                if j == i:
                    continue
                affected = set(nets_i) | set(cn[j])
                before = sum(_net_hpwl(d, nm) for nm in affected)
                d.x[i], d.x[j] = d.x[j], d.x[i]
                d.y[i], d.y[j] = d.y[j], d.y[i]
                after = sum(_net_hpwl(d, nm) for nm in affected)
                if after + 1e-9 < before:
                    improved += 1
                    break
                d.x[i], d.x[j] = d.x[j], d.x[i]
                d.y[i], d.y[j] = d.y[j], d.y[i]
        if log:
            log(f"  detail pass {ps + 1}: {improved} swaps, HPWL={d.hpwl():.1f}")
        if improved == 0:
            break
    return d.hpwl()


def place(d: PDesign, gp_iters: int = 12, dp_passes: int = 3, seed: int = 1, log=None) -> dict:
    n0 = d.hpwl()
    g = global_place(d, gp_iters, seed, log)
    legalize(d)
    legal = d.hpwl()
    det = detail_place(d, dp_passes, seed, log)
    return {"hpwl_initial": round(n0, 2), "hpwl_global": round(g, 2), "hpwl_legalized": round(legal, 2),
            "hpwl_final": round(det, 2), "core_sites": (d.core_w, d.core_rows), "core_um": (round(d.um(d.core_w), 2), round(d.core_rows * d.tech.row_um, 2))}
