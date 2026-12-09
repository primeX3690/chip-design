// cover.hpp -- turn a mapper result into a compact timed netlist (TNl) without any per-cell Python object (v12).
// Net numbering follows FlatNl / TNl: net 0 = const 0, net 1 = const 1, then the g.ni primary inputs, then the latch outputs, then one net per
// realised cell output.  The per-net toggle rate of the AIG node a net implements is carried along (power-aware sizing / power report).
#pragma once
#include <vector>
#include "aig.hpp"
#include "map.hpp"
#include "sta.hpp"
#include "tile_store.hpp"

namespace evo {

struct MappedNl {
    TNl nl;                         // comb cells, flops (type = TLib index), ports; in_delay/out_delay/out_load left at their defaults
    std::vector<float> alpha;       // per net
    int n_pi = 0, n_po = 0;
};

// ml2tl: map-lib cell index -> TLib cell index; inv_tl unused (the mapper's inverter is a map-lib cell too); ff_tl: TLib flop cell.
inline bool extract_cover(const Aig& g, const MapResult& R, const MapLib& ML, const std::vector<int>& ml2tl, const TLib& TL, int ff_tl,
                          const float* alpha_var, MappedNl& out) {
    TNl& nl = out.nl; nl = TNl();
    const int N = g.size();
    int* net_of = tls_arena().array<int>(2 * (size_t)N + 1); std::memset(net_of, 0xFF, sizeof(int) * (2 * (size_t)N + 1));        // arena scratch (recycled per tile)
    int nn = 2;
    out.alpha.assign(2, 0.0f);
    auto newnet = [&](float a) { out.alpha.push_back(a); return nn++; };
    for (int i = 0; i < g.ni; i++) { int n = newnet(alpha_var ? alpha_var[1 + i] : 0.f); net_of[(size_t)(1 + i) * 2] = n; nl.in_ids.push_back(n); nl.in_delay.push_back(0.0); }
    for (int j = 0; j < g.nl; j++) net_of[(size_t)(1 + g.ni + j) * 2] = newnet(alpha_var ? alpha_var[1 + g.ni + j] : 0.f);
    net_of[0] = 0; net_of[1] = 1;
    std::vector<int> stack;
    auto realize = [&](int root) -> int {
        stack.clear(); stack.push_back(root);
        while (!stack.empty()) {
            int key = stack.back();
            if (net_of[key] >= 0) { stack.pop_back(); continue; }
            int v = key >> 1, ph = key & 1;
            const Cand& cd = R.choice[key];
            int deps[6], nd = 0;
            if (cd.kind == C_INV || cd.kind == C_LEAF) deps[nd++] = (v << 1) | (1 - ph);
            else if (cd.kind == C_WIRE) deps[nd++] = cd.fin[0];
            else if (cd.kind == C_CELL) for (int j = 0; j < cd.nf; j++) deps[nd++] = cd.fin[j];
            bool pend = false;
            for (int j = 0; j < nd; j++) if (net_of[deps[j]] < 0) { stack.push_back(deps[j]); pend = true; }
            if (pend) continue;
            stack.pop_back();
            if (cd.kind == C_WIRE) { net_of[key] = net_of[deps[0]]; continue; }
            if (cd.kind == C_CONST) { net_of[key] = cd.cell ? 1 : 0; continue; }
            int o = newnet(alpha_var ? alpha_var[v] : 0.f);
            int ct = (cd.kind == C_CELL) ? ml2tl[cd.cell] : ml2tl[ML.inv];
            nl.type.push_back(ct); nl.out.push_back(o);
            int base = (int)nl.in.size(); nl.in.resize(base + 6, 0);
            if (cd.kind == C_CELL) for (int j = 0; j < cd.nf; j++) nl.in[base + j] = net_of[deps[j]];
            else nl.in[base] = net_of[deps[0]];
            net_of[key] = o;
        }
        return net_of[root];
    };
    for (size_t i = 0; i < g.outs.size(); i++) { int l = g.outs[i]; nl.out_ids.push_back(realize((l >> 1) * 2 + (l & 1))); nl.out_delay.push_back(0.0); nl.out_load.push_back(0.0); }
    for (int j = 0; j < g.nl; j++) {
        int nx = g.nexts[j]; if (nx < 0) return false;
        int d = realize((nx >> 1) * 2 + (nx & 1));
        nl.fftype.push_back(ff_tl); nl.ffq.push_back(net_of[(size_t)(1 + g.ni + j) * 2]); nl.ffd.push_back(d);
    }
    nl.nnets = nn; nl.nc = (int)nl.type.size(); nl.nff = g.nl;
    out.n_pi = g.ni; out.n_po = (int)g.outs.size();
    return true;
}

}  // namespace evo
