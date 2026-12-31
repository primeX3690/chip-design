// netlist.hpp -- flattened gate-level netlist helpers: netlist -> AIG (for equivalence checking / remap) and bit-parallel
// toggle simulation (switching activity for power).  Cells are described by their truth table over <=6 input pins.
#pragma once
#include <cstdint>
#include <vector>
#include "aig.hpp"
#include "tt.hpp"

namespace evo {

struct FlatNl {
    int nnets = 0;                       // net 0 = const 0, net 1 = const 1
    int ncells = 0;
    const uint64_t* tt; const int* m; const int* in; const int* out;     // in: 6 ints per cell
    int nin = 0; const int* in_ids;
    int nff = 0; const int* ff_q; const int* ff_d;
    int nout = 0; const int* out_ids;
};

// topological order of combinational cells (Kahn, ties by cell index); returns false on a combinational loop
inline bool topo_cells(const FlatNl& f, std::vector<int>& order) {
    std::vector<int> drv(f.nnets, -1), indeg(f.ncells, 0);
    for (int c = 0; c < f.ncells; c++) drv[f.out[c]] = c;
    std::vector<std::vector<int>> users(f.ncells);
    for (int c = 0; c < f.ncells; c++)
        for (int j = 0; j < f.m[c]; j++) {
            int d = drv[f.in[c * 6 + j]];
            if (d >= 0) { users[d].push_back(c); indeg[c]++; }
        }
    order.clear();
    std::vector<int> q;
    for (int c = 0; c < f.ncells; c++) if (!indeg[c]) q.push_back(c);
    size_t h = 0;
    while (h < q.size()) {
        int c = q[h++]; order.push_back(c);
        for (int u : users[c]) if (--indeg[u] == 0) q.push_back(u);
    }
    return (int)order.size() == f.ncells;
}

inline bool nl_to_aig(const FlatNl& f, Aig& g) {
    std::vector<int> order;
    if (!topo_cells(f, order)) return false;
    std::vector<int> lit(f.nnets, -1);
    lit[0] = 0; lit[1] = 1;
    for (int i = 0; i < f.nin; i++) lit[f.in_ids[i]] = g.new_input();
    for (int j = 0; j < f.nff; j++) lit[f.ff_q[j]] = g.new_latch(0);
    TreeArena& A = arena();
    if (A.T.size() > 1500000) A.reset();
    for (int c : order) {
        int m = f.m[c]; int leaves[6];
        for (int j = 0; j < m; j++) {
            leaves[j] = lit[f.in[c * 6 + j]];
            if (leaves[j] < 0) return false;
        }
        int t = shannon_tree(f.tt[c], m, -1);
        lit[f.out[c]] = eval_tree(g, t, leaves);
    }
    for (int i = 0; i < f.nout; i++) {
        if (lit[f.out_ids[i]] < 0) return false;
        g.outs.push_back(lit[f.out_ids[i]]);
    }
    for (int j = 0; j < f.nff; j++) {
        if (lit[f.ff_d[j]] < 0) return false;
        g.nexts[j] = lit[f.ff_d[j]];
    }
    return true;
}

inline uint64_t eval_tt_words(uint64_t tt, int k, const uint64_t* x, uint64_t mask) {
    if (k == 0) return (tt & 1) ? mask : 0;
    uint64_t full = FULLm(k);
    tt &= full;
    if (tt == 0) return 0;
    if (tt == full) return mask;
    int half = 1 << (k - 1);
    uint64_t lowm = half >= 64 ? ~0ull : ((1ull << half) - 1);
    uint64_t f0 = tt & lowm, f1 = (tt >> half) & lowm;
    uint64_t xv = x[k - 1];
    return ((xv & eval_tt_words(f1, k - 1, x, mask)) | (~xv & eval_tt_words(f0, k - 1, x, mask))) & mask;
}

// vecs: cycles x nin words (inputs in in_ids order). toggles[net] accumulates popcount over cycles 1..cycles-1.
inline bool nl_toggles(const FlatNl& f, int cycles, int nbits, const uint64_t* vecs, int64_t* toggles) {
    std::vector<int> order;
    if (!topo_cells(f, order)) return false;
    uint64_t mask = nbits >= 64 ? ~0ull : ((1ull << nbits) - 1);
    std::vector<uint64_t> val(f.nnets, 0), prev(f.nnets, 0), state(f.nff, 0), nstate(f.nff, 0);
    for (int cyc = 0; cyc < cycles; cyc++) {
        val[0] = 0; val[1] = mask;
        for (int i = 0; i < f.nin; i++) val[f.in_ids[i]] = vecs[(size_t)cyc * f.nin + i] & mask;
        for (int j = 0; j < f.nff; j++) val[f.ff_q[j]] = state[j] & mask;
        for (int c : order) {
            uint64_t x[6];
            for (int j = 0; j < f.m[c]; j++) x[j] = val[f.in[c * 6 + j]];
            val[f.out[c]] = eval_tt_words(f.tt[c], f.m[c], x, mask);
        }
        for (int j = 0; j < f.nff; j++) nstate[j] = val[f.ff_d[j]];
        if (cyc > 0)
            for (int n = 2; n < f.nnets; n++) toggles[n] += __builtin_popcountll((val[n] ^ prev[n]) & mask);
        prev = val;
        state = nstate;
    }
    return true;
}

}  // namespace evo
