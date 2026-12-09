"""route.py -- global router: 2-layer (H/V) gcell grid, A* maze routing per pin-to-tree connection, PathFinder-style
negotiated congestion (history cost + rip-up & reroute of nets crossing over-capacity edges).

Output per net: a list of unit segments ((layer, x, y), (layer, x2, y2)) on the gcell grid; layer 0 = horizontal,
layer 1 = vertical, a segment between layers is a via. This is GLOBAL routing: it proves routability/congestion and
yields wire lengths for parasitics; it does not assign detailed tracks or check foundry design rules."""
from __future__ import annotations

import heapq
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from evohdl.pd.design import PDesign

Node = Tuple[int, int, int]


@dataclass
class RouteResult:
    gx: int
    gy: int
    g: int
    paths: Dict[str, List[Tuple[Node, Node]]] = field(default_factory=dict)
    failed: List[str] = field(default_factory=list)
    use_h: Dict[Tuple[int, int], int] = field(default_factory=dict)      # edge (x,y)-(x+1,y)
    use_v: Dict[Tuple[int, int], int] = field(default_factory=dict)      # edge (x,y)-(x,y+1)
    cap: int = 6
    iterations: int = 0
    overflow: int = 0

    def net_len_vias(self, net: str) -> Tuple[int, int]:
        L = V = 0
        for a, b in self.paths.get(net, []):
            if a[0] != b[0]:
                V += 1
            else:
                L += 1
        return L, V


def _pin_gcell(d: PDesign, ref, g: int, gx: int, gy: int) -> Tuple[int, int]:
    px, py = d.pin_xy(ref)
    return (min(gx - 1, max(0, int(px // g))), min(gy - 1, max(0, int(py // g))))


def route(d: PDesign, max_iter: int = 10, log=None) -> RouteResult:
    t = d.tech
    g = max(1, t.gcell_sites)
    gx = max(1, -(-d.core_w // g))
    gy = max(1, -(-d.core_h // g))
    res = RouteResult(gx, gy, g, cap=t.tracks_per_gcell)
    hist_h: Dict[Tuple[int, int], float] = {}
    hist_v: Dict[Tuple[int, int], float] = {}
    use_h, use_v = res.use_h, res.use_v
    cap = t.tracks_per_gcell
    vcost = t.via_cost

    pins: Dict[str, List[Tuple[int, int]]] = {}
    for net, refs in d.nets.items():
        pts = list(dict.fromkeys(_pin_gcell(d, r, g, gx, gy) for r in refs))
        pins[net] = pts

    def edge_cost(layer: int, x: int, y: int, x2: int, y2: int, pen: float) -> float:
        if layer == 0:
            e = (min(x, x2), y)
            u, h = use_h.get(e, 0), hist_h.get(e, 0.0)
        else:
            e = (x, min(y, y2))
            u, h = use_v.get(e, 0), hist_v.get(e, 0.0)
        over = max(0, u + 1 - cap)
        return (1.0 + h) * (1.0 + pen * over)

    def route_net(net: str, pen: float) -> Optional[List[Tuple[Node, Node]]]:
        pts = pins[net]
        if len(pts) < 2:
            return []
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        margin = 3
        tree: Set[Node] = {(0, pts[0][0], pts[0][1])}
        remaining = set(pts[1:])
        segs: List[Tuple[Node, Node]] = []
        # attach pin 0 on both layers (a via to layer 1 is free of cost only if used)
        while remaining:
            ok = False
            for mg in (margin, margin * 4, 10 ** 6):
                x0, x1 = max(0, min(xs) - mg), min(gx - 1, max(xs) + mg)
                y0, y1 = max(0, min(ys) - mg), min(gy - 1, max(ys) + mg)
                tgts = {(0, p[0], p[1]) for p in remaining}
                tl = [(p[0], p[1]) for p in remaining]
                def hfun(n: Node) -> float:
                    return min(abs(n[1] - a) + abs(n[2] - b) for a, b in tl)
                pq: List[Tuple[float, float, Node]] = []
                dist: Dict[Node, float] = {}
                prev: Dict[Node, Node] = {}
                for n in tree:
                    dist[n] = 0.0
                    heapq.heappush(pq, (hfun(n), 0.0, n))
                    n2 = (1 - n[0], n[1], n[2])
                    dist[n2] = vcost
                    prev[n2] = n
                    heapq.heappush(pq, (vcost + hfun(n2), vcost, n2))
                found: Optional[Node] = None
                while pq:
                    f, dd, n = heapq.heappop(pq)
                    if dd > dist.get(n, 1e18) + 1e-12:
                        continue
                    if n in tgts:
                        found = n
                        break
                    l, x, y = n
                    nbrs = []
                    if l == 0:
                        if x > x0: nbrs.append(((0, x - 1, y), edge_cost(0, x, y, x - 1, y, pen)))
                        if x < x1: nbrs.append(((0, x + 1, y), edge_cost(0, x, y, x + 1, y, pen)))
                    else:
                        if y > y0: nbrs.append(((1, x, y - 1), edge_cost(1, x, y, x, y - 1, pen)))
                        if y < y1: nbrs.append(((1, x, y + 1), edge_cost(1, x, y, x, y + 1, pen)))
                    nbrs.append(((1 - l, x, y), vcost))
                    for m, c in nbrs:
                        nd = dd + c
                        if nd < dist.get(m, 1e18) - 1e-12:
                            dist[m] = nd
                            prev[m] = n
                            heapq.heappush(pq, (nd + hfun(m), nd, m))
                if found is None:
                    continue
                # backtrack to the tree
                cur = found
                path = [cur]
                while cur not in tree:
                    cur = prev[cur]
                    path.append(cur)
                for a, b in zip(path[1:], path[:-1]):
                    segs.append((a, b))
                    tree.add(a)
                    tree.add(b)
                remaining.discard((found[1], found[2]))
                ok = True
                break
            if not ok:
                return None
        return segs

    def apply(net: str, segs, sign: int):
        for a, b in segs:
            if a[0] != b[0]:
                continue
            if a[0] == 0:
                e = (min(a[1], b[1]), a[2])
                use_h[e] = use_h.get(e, 0) + sign
            else:
                e = (a[1], min(a[2], b[2]))
                use_v[e] = use_v.get(e, 0) + sign

    def overflow_edges():
        oh = {e for e, u in use_h.items() if u > cap}
        ov = {e for e, u in use_v.items() if u > cap}
        return oh, ov

    order = sorted(pins, key=lambda n: (len(pins[n]), sum(abs(a - b) for a, b in zip(
        (min(p[0] for p in pins[n]), min(p[1] for p in pins[n])), (max(p[0] for p in pins[n]), max(p[1] for p in pins[n]))))))
    for net in order:
        segs = route_net(net, 0.5)
        if segs is None:
            res.failed.append(net)
            continue
        res.paths[net] = segs
        apply(net, segs, +1)
    for it in range(1, max_iter + 1):
        oh, ov = overflow_edges()
        res.iterations = it
        n_over = sum(use_h[e] - cap for e in oh) + sum(use_v[e] - cap for e in ov)
        if log:
            log(f"  route iter {it}: overflow={n_over} on {len(oh) + len(ov)} edges")
        if n_over == 0:
            break
        for e in oh: hist_h[e] = hist_h.get(e, 0.0) + 0.8
        for e in ov: hist_v[e] = hist_v.get(e, 0.0) + 0.8
        rip = []
        for net, segs in res.paths.items():
            for a, b in segs:
                if a[0] == b[0] and ((a[0] == 0 and (min(a[1], b[1]), a[2]) in oh) or (a[0] == 1 and (a[1], min(a[2], b[2])) in ov)):
                    rip.append(net)
                    break
        for net in rip:
            apply(net, res.paths[net], -1)
        for net in rip:
            segs = route_net(net, 2.0 + it)
            if segs is None:
                res.failed.append(net)
                del res.paths[net]
                continue
            res.paths[net] = segs
            apply(net, segs, +1)
    oh, ov = overflow_edges()
    res.overflow = sum(use_h[e] - cap for e in oh) + sum(use_v[e] - cap for e in ov)
    return res
