// partition.hpp -- Fiduccia-Mattheyses hypergraph bisection (+ recursive k-way) on AIG netlists.
// Vertices = AND nodes; one hyperedge per node that has >=1 AND fanout: {driver} u {AND fanouts}. Minimises the number of cut
// hyperedges (= wires crossing partitions) under a balance constraint. Deterministic (no randomness; ties by vertex index).
#pragma once
#include <algorithm>
#include <cstdint>
#include <vector>
#include "aig.hpp"

namespace evo {

struct Hyper {
    int n = 0;                                   // vertices
    std::vector<int> estart, epins;              // CSR hyperedge -> pins
    std::vector<int> vstart, vedges;             // CSR vertex -> hyperedges
    int m() const { return (int)estart.size() - 1; }
    void build_vertex_index() {
        std::vector<int> deg(n, 0);
        for (int p : epins) deg[p]++;
        vstart.assign(n + 1, 0);
        for (int v = 0; v < n; v++) vstart[v + 1] = vstart[v] + deg[v];
        vedges.assign(epins.size(), 0);
        std::vector<int> pos(vstart.begin(), vstart.end() - 1);
        for (int e = 0; e < m(); e++) for (int q = estart[e]; q < estart[e + 1]; q++) vedges[pos[epins[q]]++] = e;
    }
};

// Build the hypergraph of the AND nodes. vid[var] = vertex index or -1.
inline Hyper aig_hypergraph(const Aig& g, std::vector<int>& vid, std::vector<int>& vars) {
    vid.assign(g.size(), -1); vars.clear();
    for (int v = 1; v < g.size(); v++) if (g.kd(v) == K_A) { vid[v] = (int)vars.size(); vars.push_back(v); }
    Hyper h; h.n = (int)vars.size();
    std::vector<std::vector<int>> fo(g.size());
    for (int v = 1; v < g.size(); v++)
        if (g.kd(v) == K_A) {
            int a = g.f0[v] >> 1, b = g.f1[v] >> 1;
            if (vid[a] >= 0) fo[a].push_back(vid[v]);
            if (b != a && vid[b] >= 0) fo[b].push_back(vid[v]);
        }
    h.estart.push_back(0);
    for (int v = 1; v < g.size(); v++)
        if (vid[v] >= 0 && !fo[v].empty()) {
            h.epins.push_back(vid[v]);
            for (int u : fo[v]) h.epins.push_back(u);
            h.estart.push_back((int)h.epins.size());
        }
    h.build_vertex_index();
    return h;
}

inline long cut_size(const Hyper& h, const std::vector<int>& part) {
    long c = 0;
    for (int e = 0; e < h.m(); e++) {
        int p0 = part[h.epins[h.estart[e]]]; bool cut = false;
        for (int q = h.estart[e] + 1; q < h.estart[e + 1]; q++) if (part[h.epins[q]] != p0) { cut = true; break; }
        c += cut;
    }
    return c;
}

// One FM bisection of the vertex subset `verts` (global ids) in-place on side[] (0/1). Returns the cut of the subset.
inline long fm_bisect(const Hyper& h, const std::vector<int>& verts, std::vector<char>& side, double balance, int max_passes) {
    int nv = (int)verts.size();
    std::vector<int> loc(h.n, -1);
    for (int i = 0; i < nv; i++) loc[verts[i]] = i;
    // edges restricted to the subset
    std::vector<int> es, ep; es.push_back(0);
    for (int e = 0; e < h.m(); e++) {
        int cnt = 0;
        for (int q = h.estart[e]; q < h.estart[e + 1]; q++) if (loc[h.epins[q]] >= 0) cnt++;
        if (cnt < 2) continue;
        for (int q = h.estart[e]; q < h.estart[e + 1]; q++) if (loc[h.epins[q]] >= 0) ep.push_back(loc[h.epins[q]]);
        es.push_back((int)ep.size());
    }
    int ne = (int)es.size() - 1;
    std::vector<int> vs(nv + 1, 0), ve(ep.size());
    for (int p : ep) vs[p + 1]++;
    for (int i = 0; i < nv; i++) vs[i + 1] += vs[i];
    { std::vector<int> pos(vs.begin(), vs.end() - 1);
      for (int e = 0; e < ne; e++) for (int q = es[e]; q < es[e + 1]; q++) ve[pos[ep[q]]++] = e; }
    int maxdeg = 1;
    for (int i = 0; i < nv; i++) maxdeg = std::max(maxdeg, vs[i + 1] - vs[i]);
    std::vector<char> sd(nv);
    for (int i = 0; i < nv; i++) sd[i] = side[verts[i]];
    long total = nv; long lo = (long)((1.0 - balance) * total / 2.0), hi = total - lo;      // allowed size range of side 0
    auto cutnow = [&]() { long c = 0; for (int e = 0; e < ne; e++) { bool a = false, b = false; for (int q = es[e]; q < es[e + 1]; q++) (sd[ep[q]] ? b : a) = true; c += a && b; } return c; };
    long best_cut = cutnow();
    for (int pass = 0; pass < max_passes; pass++) {
        std::vector<int> cnt0(ne, 0), cnt1(ne, 0), gain(nv, 0);
        for (int e = 0; e < ne; e++) for (int q = es[e]; q < es[e + 1]; q++) (sd[ep[q]] ? cnt1[e] : cnt0[e])++;
        long size0 = 0; for (int i = 0; i < nv; i++) size0 += (sd[i] == 0);
        for (int i = 0; i < nv; i++)
            for (int q = vs[i]; q < vs[i + 1]; q++) {
                int e = ve[q]; int from = sd[i] ? cnt1[e] : cnt0[e], to = sd[i] ? cnt0[e] : cnt1[e];
                if (from == 1) gain[i]++;
                if (to == 0) gain[i]--;
            }
        // bucket structure with lazy invalidation
        int off = maxdeg; std::vector<std::vector<int>> bucket(2 * maxdeg + 1);
        std::vector<char> locked(nv, 0);
        std::vector<int> maxg(1, -off);
        for (int i = nv - 1; i >= 0; i--) bucket[gain[i] + off].push_back(i);        // pop_back yields lowest index first on ties
        int top = 2 * maxdeg;
        std::vector<int> moves; long cur = 0, bestd = 0; int best_len = 0; long csz0 = size0;
        for (int step = 0; step < nv; step++) {
            int pick = -1;
            while (top >= 0 && pick < 0) {
                auto& bk = bucket[top];
                while (!bk.empty()) {
                    int v = bk.back();
                    if (locked[v] || gain[v] + off != top) { bk.pop_back(); continue; }
                    long ns0 = csz0 + (sd[v] ? 1 : -1);
                    if (ns0 < lo || ns0 > hi) {                  // balance-violating move: skip this vertex for now
                        bk.pop_back(); locked[v] = 2; moves.push_back(-v - 1); continue;
                    }
                    pick = v; bk.pop_back(); break;
                }
                if (pick < 0) top--;
            }
            if (pick < 0) break;
            int v = pick; locked[v] = 1;
            csz0 += sd[v] ? 1 : -1;
            cur -= gain[v];
            for (int q = vs[v]; q < vs[v + 1]; q++) {
                int e = ve[q];
                int& from = sd[v] ? cnt1[e] : cnt0[e]; int& to = sd[v] ? cnt0[e] : cnt1[e];
                auto upd = [&](int u, int d) { if (locked[u] == 1) return; gain[u] += d; if (locked[u] == 2) return; bucket[gain[u] + off].push_back(u); if (gain[u] + off > top) top = gain[u] + off; };
                if (to == 0) { for (int r = es[e]; r < es[e + 1]; r++) upd(ep[r], 1); }
                else if (to == 1) { for (int r = es[e]; r < es[e + 1]; r++) if (sd[ep[r]] != sd[v]) { upd(ep[r], -1); break; } }
                from--; to++;
                if (from == 0) { for (int r = es[e]; r < es[e + 1]; r++) upd(ep[r], -1); }
                else if (from == 1) { for (int r = es[e]; r < es[e + 1]; r++) if (sd[ep[r]] == sd[v] && ep[r] != v) { upd(ep[r], 1); break; } }
            }
            sd[v] ^= 1;
            moves.push_back(v);
            if (-cur > bestd) { bestd = -cur; best_len = (int)moves.size(); }
        }
        // roll back to the best prefix (moves with negative id are skipped vertices, not flips)
        for (int i = (int)moves.size() - 1; i >= best_len; i--) if (moves[i] >= 0) sd[moves[i]] ^= 1;
        long c = cutnow();
        if (c < best_cut) best_cut = c; else if (bestd <= 0) break;
    }
    for (int i = 0; i < nv; i++) side[verts[i]] = sd[i];
    return best_cut;
}

// recursive k-way partition (k need not be a power of two); initial split = topological (levelised) order halves.
inline long partition_kway(const Hyper& h, int k, double balance, int passes, std::vector<int>& part) {
    part.assign(h.n, 0);
    struct Job { std::vector<int> verts; int base, parts; };
    std::vector<Job> stack;
    { Job j; j.verts.resize(h.n); for (int i = 0; i < h.n; i++) j.verts[i] = i; j.base = 0; j.parts = k; stack.push_back(std::move(j)); }
    std::vector<char> side(h.n, 0);
    while (!stack.empty()) {
        Job j = std::move(stack.back()); stack.pop_back();
        if (j.parts <= 1 || j.verts.size() < 2) { for (int v : j.verts) part[v] = j.base; continue; }
        int p0 = j.parts / 2, p1 = j.parts - p0;
        long n0 = (long)j.verts.size() * p0 / j.parts;
        for (size_t i = 0; i < j.verts.size(); i++) side[j.verts[i]] = (long)i < n0 ? 0 : 1;      // vertices are in topological order
        // an unbalanced target (odd k) is handled by weighting the allowed range through `balance` around n0
        fm_bisect(h, j.verts, side, balance, passes);
        Job a, b; a.base = j.base; a.parts = p0; b.base = j.base + p0; b.parts = p1;
        for (int v : j.verts) (side[v] ? b.verts : a.verts).push_back(v);
        stack.push_back(std::move(b)); stack.push_back(std::move(a));
    }
    return cut_size(h, part);
}


// ======================================================================================================================
// Multilevel ACYCLIC partitioning (v9): heavy-connectivity matching coarsening -> topological prefix initial split on the coarsest
// graph -> projection + directed boundary refinement at every level.
// Acyclicity invariant: block id never decreases along a net (driver block <= sink block), so blocks can be processed in index
// order and the quotient graph is a DAG -- required to optimise/map blocks independently and stitch them back without creating
// combinational loops.  Vertices must be numbered topologically and pins[0] of every net is its driver (aig_hypergraph does both).
// Deterministic: no hashing, no randomness; ties by vertex index.
// ======================================================================================================================
struct MLLevel { Hyper h; std::vector<long> w; std::vector<int> map_to_coarse; };   // map: this level's vertex -> next coarser vertex

inline Hyper coarsen_graph(const Hyper& h, const std::vector<int>& cmap, int nc) {
    Hyper c; c.n = nc; c.estart.push_back(0);
    std::vector<int> mark(nc, -1);
    for (int e = 0; e < h.m(); e++) {
        size_t start = c.epins.size();
        for (int q = h.estart[e]; q < h.estart[e + 1]; q++) { int u = cmap[h.epins[q]]; if (mark[u] == e) continue; mark[u] = e; c.epins.push_back(u); }
        if (c.epins.size() - start < 2) { c.epins.resize(start); continue; }
        // driver cluster must stay first: it is the cluster of the original driver pin (pins[0] of the fine edge)
        int d = cmap[h.epins[h.estart[e]]];
        for (size_t q = start; q < c.epins.size(); q++) if (c.epins[q] == d) { std::swap(c.epins[q], c.epins[start]); break; }
        c.estart.push_back((int)c.epins.size());
    }
    c.build_vertex_index();
    return c;
}

inline long ml_cut(const Hyper& h, const std::vector<int>& p) { return cut_size(h, p); }

// forward repair: sink block >= driver block (one pass is exact on a topologically numbered DAG)
inline void ml_repair(const Hyper& h, std::vector<int>& p) {
    std::vector<int> low(h.n, 0);
    for (int v = 0; v < h.n; v++) { if (p[v] < low[v]) p[v] = low[v];
        for (int q = h.vstart[v]; q < h.vstart[v + 1]; q++) { int e = h.vedges[q]; if (h.epins[h.estart[e]] != v) continue;
            for (int r = h.estart[e] + 1; r < h.estart[e + 1]; r++) low[h.epins[r]] = std::max(low[h.epins[r]], p[v]); } }
    for (int v = 0; v < h.n; v++) if (p[v] < low[v]) p[v] = low[v];
}

inline void ml_refine(const Hyper& h, const std::vector<long>& w, int k, double balance, int passes, std::vector<int>& p) {
    long total = 0; for (long x : w) total += x;
    long cap = (long)((1.0 + balance) * (double)total / k) + 1;
    std::vector<long> sz(k, 0); for (int v = 0; v < h.n; v++) sz[p[v]] += w[v];
    for (int pass = 0; pass < passes; pass++) {
        long moved = 0;
        for (int v = 0; v < h.n; v++) {
            int b = p[v], lo = 0, hi = k - 1;
            for (int q = h.vstart[v]; q < h.vstart[v + 1]; q++) {
                int e = h.vedges[q]; int d = h.epins[h.estart[e]];
                if (d == v) { for (int r = h.estart[e] + 1; r < h.estart[e + 1]; r++) hi = std::min(hi, p[h.epins[r]]); }
                else lo = std::max(lo, p[d]);
            }
            if (lo > hi) continue;
            long bestg = 0; int bt = b;
            for (int t = std::max(lo, b - 1); t <= std::min(hi, b + 1); t++) {
                if (t == b || sz[t] + w[v] > cap) continue;
                long g = 0;
                for (int q = h.vstart[v]; q < h.vstart[v + 1]; q++) {
                    int e = h.vedges[q]; int n = h.estart[e + 1] - h.estart[e]; if (n > 64) continue;
                    int first = -1; bool mixed = false;
                    for (int r = h.estart[e]; r < h.estart[e + 1]; r++) { int u = h.epins[r]; if (u == v) continue; int bu = p[u]; if (first < 0) first = bu; else if (bu != first) mixed = true; }
                    if (first < 0) continue;
                    bool before = mixed || first != b, after = mixed || first != t;
                    g += (int)before - (int)after;
                }
                bool better = g > bestg || (g == bestg && g == 0 && bt == b && sz[b] > sz[t] + w[v] + w[v]);   // zero-gain move only if it improves balance
                if (better) { bestg = g; bt = t; }
            }
            if (bt != b) { sz[b] -= w[v]; sz[bt] += w[v]; p[v] = bt; moved++; }
        }
        if (!moved) break;
    }
}

// push surplus back to earlier blocks: lowest-index vertices of an over-cap block move to block b-1 when all their drivers allow it
inline void ml_balance(const Hyper& h, const std::vector<long>& w, int k, double balance, std::vector<int>& p) {
    long total = 0; for (long x : w) total += x;
    long cap = (long)((1.0 + balance) * (double)total / k) + 1;
    std::vector<long> sz(k, 0); for (int v = 0; v < h.n; v++) sz[p[v]] += w[v];
    for (int rep = 0; rep < 4; rep++) {
        bool any = false;
        for (int b = k - 1; b >= 1; b--) {
            for (int v = 0; v < h.n && sz[b] > cap && sz[b - 1] + 1 <= cap; v++) {
                if (p[v] != b) continue;
                int lo = 0;
                for (int q = h.vstart[v]; q < h.vstart[v + 1]; q++) { int e = h.vedges[q]; int d = h.epins[h.estart[e]]; if (d != v) lo = std::max(lo, p[d]); }
                if (lo > b - 1 || sz[b - 1] + w[v] > cap) continue;
                p[v] = b - 1; sz[b] -= w[v]; sz[b - 1] += w[v]; any = true;
            }
        }
        if (!any) break;
    }
}

inline long partition_multilevel(const Hyper& h0, int k, double balance, int passes, std::vector<int>& part, long* levels_out = nullptr) {
    std::vector<MLLevel> L; L.push_back(MLLevel{h0, std::vector<long>(h0.n, 1), {}});
    const int stop = std::max(2000, 40 * k);
    while (L.back().h.n > stop) {
        const Hyper& h = L.back().h; const auto& w = L.back().w; int n = h.n;
        long total = 0; for (long x : w) total += x;
        long wmax = std::max<long>(2, total / (8L * k));
        std::vector<int> mate(n, -1); std::vector<double> score(n, 0.0); std::vector<int> touched;
        const int win = std::max(8, n / (16 * k));       // only merge vertices that are close in topological order (a far merge ratchets whole cones into late blocks)
        for (int v = 0; v < n; v++) {
            if (mate[v] >= 0) continue;
            touched.clear();
            for (int q = h.vstart[v]; q < h.vstart[v + 1]; q++) {
                int e = h.vedges[q]; int sz = h.estart[e + 1] - h.estart[e]; if (sz > 16) continue;
                double s = 1.0 / (sz - 1);
                for (int r = h.estart[e]; r < h.estart[e + 1]; r++) { int u = h.epins[r]; if (u == v || mate[u] >= 0 || std::abs(u - v) > win) continue; if (score[u] == 0.0) touched.push_back(u); score[u] += s; }
            }
            int bu = -1; double bs = 0;
            for (int u : touched) { if (w[v] + w[u] <= wmax && (score[u] > bs || (score[u] == bs && u < bu))) { bs = score[u]; bu = u; } score[u] = 0.0; }
            if (bu >= 0) { mate[v] = bu; mate[bu] = v; }
        }
        std::vector<int> cmap(n, -1); int nc = 0;
        for (int v = 0; v < n; v++) { if (cmap[v] >= 0) continue; cmap[v] = nc; if (mate[v] >= 0) cmap[mate[v]] = nc; nc++; }
        if (nc > n * 95 / 100) break;                                   // coarsening stalled
        std::vector<long> cw(nc, 0); for (int v = 0; v < n; v++) cw[cmap[v]] += w[v];
        Hyper c = coarsen_graph(h, cmap, nc);
        L.back().map_to_coarse = cmap;
        L.push_back(MLLevel{std::move(c), std::move(cw), {}});
    }
    // initial split: weight prefix in vertex order of the coarsest graph
    std::vector<int> p(L.back().h.n);
    { long total = 0; for (long x : L.back().w) total += x; long acc = 0;
      for (int v = 0; v < L.back().h.n; v++) { p[v] = (int)std::min<long>(k - 1, acc * k / std::max<long>(1, total)); acc += L.back().w[v]; } }
    ml_repair(L.back().h, p); ml_refine(L.back().h, L.back().w, k, balance, passes, p);
    for (int lv = (int)L.size() - 2; lv >= 0; lv--) {
        std::vector<int> q(L[lv].h.n);
        for (int v = 0; v < L[lv].h.n; v++) q[v] = p[L[lv].map_to_coarse[v]];
        p.swap(q);
        ml_repair(L[lv].h, p); ml_refine(L[lv].h, L[lv].w, k, balance, passes, p);
    }
    ml_repair(h0, p);
    { std::vector<long> w1(h0.n, 1); ml_balance(h0, w1, k, balance, p); ml_refine(h0, w1, k, balance, passes, p); ml_repair(h0, p); }
    part = p;
    if (levels_out) *levels_out = (long)L.size();
    return cut_size(h0, part);
}

}  // namespace evo
