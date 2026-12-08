// odc.hpp -- window-based Observability-Don't-Care pruning (k <= 6 leaves).
//
// For an AND node v: take its transitive fanout cone C up to `depth` levels (v's fanouts are always inside C; v must not drive a primary
// output), the window leaves L = fanins of C-nodes outside C (|L| <= 6, so every function is one 64-bit truth table over L), and the window
// outputs O = nodes of C \ {v} with a fanout outside C or a primary output.  With v forced to 0 / to 1 the outputs are out0[o] / out1[o]; the
// care set  care(L) = OR_o (out0[o] ^ out1[o])  is exactly where v is observable.  Any replacement r (constant, a leaf literal, or the AND of
// two leaf literals) with  (r ^ v_natural) & care == 0  leaves every window output unchanged *for every leaf assignment*, so the circuit
// function is preserved no matter what the leaves actually compute.
// Several replacements are compatible if their cones are disjoint: every accepted replacement locks all nodes of its cone C (later windows
// may not contain a locked node; they may use it only as a leaf).
// Gain = MFFC(v) minus the new node (0 for constants / leaf literals, <= 1 for AND of two leaf literals).  Deterministic: node order, then
// candidate order (constants, leaf literals by index, pairs by index), first improving wins.
#pragma once
#include <vector>
#include "aig.hpp"

namespace evo {

struct OdcStats { long windows = 0, replaced = 0, saved = 0; };

inline Aig odc_prune(const Aig& g, OdcStats* st = nullptr, int max_leaves = 6, int max_depth = 3, int max_cone = 24) {
    const int N = g.size();
    std::vector<int> fs(N + 1, 0), fl;
    for (int v = 1; v < N; v++) if (g.is_and(v)) { fs[(g.f0[v] >> 1) + 1]++; fs[(g.f1[v] >> 1) + 1]++; }
    for (int v = 0; v < N; v++) fs[v + 1] += fs[v];
    fl.assign(fs[N], 0);
    { std::vector<int> pos(fs.begin(), fs.end() - 1);
      for (int v = 1; v < N; v++) if (g.is_and(v)) { fl[pos[g.f0[v] >> 1]++] = v; if ((g.f1[v] >> 1) != (g.f0[v] >> 1)) fl[pos[g.f1[v] >> 1]++] = v; else fl[pos[g.f1[v] >> 1]++] = v; } }
    std::vector<int> fan(N, 0); std::vector<uint8_t> is_po(N, 0), locked(N, 0), dead(N, 0);
    for (int v = 1; v < N; v++) if (g.is_and(v)) { fan[g.f0[v] >> 1]++; fan[g.f1[v] >> 1]++; }
    std::vector<int> roots; g.roots(roots);
    for (int l : roots) { fan[l >> 1]++; is_po[l >> 1] = 1; }
    struct Rep { int kind = 0; int a = 0, b = 0, c = 0; };            // 0 none, 1 const (a = 0/1), 2 literal a ^ c, 3 AND(a, b) ^ c  (literals over OLD vars)
    std::vector<Rep> rep(N);
    OdcStats local; OdcStats& S = st ? *st : local;

    std::function<int(int)> mffc_deref = [&](int v) -> int {            // dereference v's fanins recursively; returns nodes freed (excl. v itself)
        int n = 0;
        for (int l : {g.f0[v], g.f1[v]}) { int u = l >> 1; if (u == 0 || !g.is_and(u)) { if (u) fan[u]--; continue; } if (--fan[u] == 0) n += 1 + mffc_deref(u); }
        return n;
    };
    std::function<void(int)> mffc_ref = [&](int v) {
        for (int l : {g.f0[v], g.f1[v]}) { int u = l >> 1; if (u == 0 || !g.is_and(u)) { if (u) fan[u]++; continue; } if (fan[u]++ == 0) mffc_ref(u); }
    };

    for (int v = 1; v < N; v++) {
        if (!g.is_and(v) || locked[v] || dead[v] || is_po[v] || fan[v] == 0) continue;
        // cone by levels
        std::vector<int> best_cone, best_leaves; int bestd = 0;
        for (int depth = max_depth; depth >= 1; depth--) {
            std::vector<int> cone{v}; std::vector<uint8_t> inC;                       // membership via sorted small vector
            std::vector<int> frontier{v}; bool bad = false;
            for (int d = 0; d < depth && !bad; d++) {
                std::vector<int> nxt;
                for (int x : frontier) for (int k = fs[x]; k < fs[x + 1]; k++) {
                    int w = fl[k]; if (dead[w]) continue;
                    if (std::find(cone.begin(), cone.end(), w) == cone.end()) { cone.push_back(w); nxt.push_back(w); }
                }
                frontier.swap(nxt);
                if ((int)cone.size() > max_cone) bad = true;
            }
            if (bad) continue;
            bool lockhit = false; for (int c : cone) if (locked[c]) lockhit = true;
            if (lockhit) continue;
            std::vector<int> leaves;
            for (int c : cone) for (int l : {g.f0[c], g.f1[c]}) { int u = l >> 1; if (u && std::find(cone.begin(), cone.end(), u) == cone.end() && std::find(leaves.begin(), leaves.end(), u) == leaves.end()) leaves.push_back(u); }
            if ((int)leaves.size() > max_leaves) continue;
            best_cone = cone; best_leaves = leaves; bestd = depth; break;
        }
        if (!bestd) continue;
        S.windows++;
        const auto& cone = best_cone; const auto& leaves = best_leaves; int nl = (int)leaves.size();
        // v's fanouts must all lie in the cone (guaranteed by depth >= 1) and every cone node other than v is processed in id order
        uint64_t full = nl == 6 ? ~0ull : ((1ull << (1 << nl)) - 1);
        static const uint64_t VAR[6] = {0xAAAAAAAAAAAAAAAAull, 0xCCCCCCCCCCCCCCCCull, 0xF0F0F0F0F0F0F0F0ull, 0xFF00FF00FF00FF00ull, 0xFFFF0000FFFF0000ull, 0xFFFFFFFF00000000ull};
        auto leaf_tt = [&](int u) -> uint64_t { for (int i = 0; i < nl; i++) if (leaves[i] == u) return VAR[i] & full; return 0; };
        std::vector<int> ord(cone); std::sort(ord.begin(), ord.end());
        auto eval = [&](int force /*-1 natural, 0, 1*/, std::vector<uint64_t>& val_cone) {
            val_cone.assign(ord.size(), 0);
            auto get = [&](int lit) -> uint64_t {
                int u = lit >> 1; uint64_t t;
                if (u == 0) t = 0;
                else { auto it = std::find(ord.begin(), ord.end(), u); t = it != ord.end() ? val_cone[it - ord.begin()] : leaf_tt(u); }
                return (lit & 1) ? (~t & full) : t;
            };
            for (size_t i = 0; i < ord.size(); i++) {
                int c = ord[i];
                if (c == v && force >= 0) { val_cone[i] = force ? full : 0; continue; }
                val_cone[i] = get(g.f0[c]) & get(g.f1[c]);
            }
        };
        std::vector<uint64_t> nat, v0, v1; eval(-1, nat); eval(0, v0); eval(1, v1);
        uint64_t care = 0;
        for (size_t i = 0; i < ord.size(); i++) {
            int c = ord[i]; if (c == v) continue;
            bool out = false;
            for (int k = fs[c]; k < fs[c + 1]; k++) if (!dead[fl[k]] && std::find(cone.begin(), cone.end(), fl[k]) == cone.end()) out = true;
            if (is_po[c]) out = true;
            if (out) care |= (v0[i] ^ v1[i]);
        }
        uint64_t vt = nat[std::find(ord.begin(), ord.end(), v) - ord.begin()];
        // candidates
        Rep r; bool found = false; int newn = 0;
        if (((0 ^ vt) & care) == 0) { r.kind = 1; r.a = 0; found = true; }
        else if (((full ^ vt) & care) == 0) { r.kind = 1; r.a = 1; found = true; }
        for (int i = 0; i < nl && !found; i++) for (int c = 0; c < 2 && !found; c++) {
            uint64_t t = leaf_tt(leaves[i]); if (c) t = ~t & full;
            if (((t ^ vt) & care) == 0) { r.kind = 2; r.a = leaves[i] * 2; r.c = c; found = true; }
        }
        for (int i = 0; i < nl && !found; i++) for (int j = i + 1; j < nl && !found; j++)
            for (int ci = 0; ci < 2 && !found; ci++) for (int cj = 0; cj < 2 && !found; cj++) for (int co = 0; co < 2 && !found; co++) {
                uint64_t a = leaf_tt(leaves[i]), b = leaf_tt(leaves[j]); if (ci) a = ~a & full; if (cj) b = ~b & full;
                uint64_t t = a & b; if (co) t = ~t & full;
                if (((t ^ vt) & care) == 0 && !(t == vt)) { r.kind = 3; r.a = leaves[i] * 2 + ci; r.b = leaves[j] * 2 + cj; r.c = co; newn = 1; found = true; }
            }
        if (!found) continue;
        // functional identity replacements are no-ops
        int freed = 1 + mffc_deref(v);                                   // v and everything only v used
        if (freed - newn < 1) { mffc_ref(v); continue; }                 // no gain
        // commit: v disappears; its fanouts now read the replacement
        rep[v] = r; dead[v] = 1;
        for (int c : cone) locked[c] = 1;
        S.replaced++; S.saved += freed - newn;
        // reference counts of the replacement target
        if (r.kind == 2) fan[r.a >> 1] += fan[v]; else if (r.kind == 3) { fan[r.a >> 1] += 1; fan[r.b >> 1] += 1; }
        // (v's own fanout references were moved onto the replacement: recounted lazily by MFFC of later windows, which never touch locked nodes)
    }
    // rebuild
    Aig out; std::vector<int> m(N, 0);
    for (int i = 0; i < g.ni; i++) m[1 + i] = out.new_input();
    for (int j = 0; j < g.nl; j++) m[1 + g.ni + j] = out.new_latch(g.latch_init[j]);
    auto ml = [&](int lit) { return m[lit >> 1] ^ (lit & 1); };
    for (int v = 1 + g.ni + g.nl; v < N; v++) {
        if (!g.is_and(v)) continue;
        const Rep& r = rep[v];
        if (r.kind == 1) m[v] = r.a;
        else if (r.kind == 2) m[v] = ml(r.a) ^ r.c;
        else if (r.kind == 3) m[v] = out.AND(ml(r.a), ml(r.b)) ^ r.c;
        else m[v] = out.AND(ml(g.f0[v]), ml(g.f1[v]));
    }
    for (int l : g.outs) out.outs.push_back(ml(l));
    for (int j = 0; j < g.nl; j++) out.nexts[j] = g.nexts[j] < 0 ? -1 : ml(g.nexts[j]);
    return out.cleanup();
}

}  // namespace evo
