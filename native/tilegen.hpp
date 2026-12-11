// tilegen.hpp -- deterministic tile generators for the 100M-gate harness (v12), built directly in the packed AIG arena.
//   gen_mac_pipe : pipelined multiply-accumulate tile  acc_out = a*b + acc_in  (w x w carry-save array, a register stage every `rows_per_stage`
//                  rows, registered outputs).  Mode A repeats ONE such tile (hierarchical SoC; every instance identical -> dedup).
//   gen_irregular: seeded irregular datapath/control logic: XOR / MAJ / MUX / AND-OR primitives with local + long-range fan-in, register ranks
//                  every `reg_every` primitives, dangling nodes folded into XOR trees.  Different seeds are structurally different (no dedup).
// Latches must precede AND nodes in the arena, so every generator runs twice: a counting pass sizes the register file, the real pass builds.
#pragma once
#include <functional>
#include <vector>
#include "aig.hpp"
#include "bridge.hpp"

namespace evo {

struct GenCtx {                                   // either counts latches (count_only) or builds into g
    Aig* g = nullptr; bool count_only = false; int nlatch = 0, next_latch = 0;
    int lat() { if (count_only) { nlatch++; return 2; } int v = next_latch++; return (1 + g->ni + v) * 2; }
    void set_next(int latch_lit, int d) { if (!count_only) g->nexts[(latch_lit >> 1) - 1 - g->ni] = d; }
    int AND(int a, int b) { return count_only ? (a ^ b ^ 4) : g->AND(a, b); }
    int XOR(int a, int b) { return count_only ? (a ^ b ^ 6) : g_xor(*g, a, b); }
    int OR(int a, int b) { return count_only ? (a ^ b ^ 8) : g_or(*g, a, b); }
};

struct Rng { uint64_t s; explicit Rng(uint64_t x) : s(x * 0x9E3779B97F4A7C15ull + 0x1234567ull) { next(); next(); } uint64_t next() { s ^= s << 13; s ^= s >> 7; s ^= s << 17; return s; } uint32_t u(uint32_t n) { return (uint32_t)(next() % n); } };

// outputs: acc_out[0..2w).  inputs: a[w] b[w] acc_in[2w].
inline void mac_pipe_build(GenCtx& C, int w, int rows_per_stage, const std::vector<int>& ain, const std::vector<int>& bin, const std::vector<int>& cin, std::vector<int>& outs) {
    std::vector<int> a = ain, b = bin, S(w, 0), Cc(w, 0), P;                  // P: product bits finalised so far
    auto stage = [&](std::vector<int>& v) { for (int& x : v) { int q = C.lat(); C.set_next(q, x); x = q; } };
    for (int i = 0; i < w; i++) {
        if (i == 0) { for (int j = 0; j < w; j++) { S[j] = C.AND(a[j], b[0]); Cc[j] = 0; } }
        else {
            P.push_back(S[0]);
            std::vector<int> S2(w), C2(w);
            for (int j = 0; j < w; j++) {
                int pp = C.AND(a[j], b[i]), sp = (j + 1 < w) ? S[j + 1] : 0;
                int t = C.XOR(pp, sp), s = C.XOR(t, Cc[j]), co = C.OR(C.AND(pp, sp), C.AND(t, Cc[j])); S2[j] = s; C2[j] = co;
            }
            S.swap(S2); Cc.swap(C2);
        }
        if ((i + 1) % rows_per_stage == 0 && i + 1 < w) { stage(a); stage(b); stage(S); stage(Cc); stage(P); }
    }
    // final carry-propagate add of S, C and the accumulator input
    std::vector<int> prod = P; prod.push_back(S[0]);
    int carry = 0; std::vector<int> hi;
    for (int k = 0; k < w; k++) { int x = (k < w - 1) ? S[k + 1] : 0, y = Cc[k]; int t = C.XOR(x, y), s = C.XOR(t, carry); carry = C.OR(C.AND(x, y), C.AND(t, carry)); hi.push_back(s); }
    for (int x : hi) prod.push_back(x);                                         // 2w product bits
    carry = 0;
    for (int k = 0; k < 2 * w; k++) { int x = prod[k], y = cin[k]; int t = C.XOR(x, y), s = C.XOR(t, carry); carry = C.OR(C.AND(x, y), C.AND(t, carry)); int q = C.lat(); C.set_next(q, s); outs.push_back(q); }
}

inline Aig gen_mac_pipe(int w, int rows_per_stage) {
    GenCtx cnt; cnt.count_only = true; std::vector<int> d(w, 2), dc(2 * w, 2), o; mac_pipe_build(cnt, w, rows_per_stage, d, d, dc, o);
    Aig g; g.reserve((size_t)w * w * 14 + 64);
    std::vector<int> a(w), b(w), c(2 * w);
    for (int i = 0; i < w; i++) a[i] = g.new_input();
    for (int i = 0; i < w; i++) b[i] = g.new_input();
    for (int i = 0; i < 2 * w; i++) c[i] = g.new_input();
    for (int j = 0; j < cnt.nlatch; j++) g.new_latch(0);
    GenCtx R; R.g = &g; std::vector<int> outs; mac_pipe_build(R, w, rows_per_stage, a, b, c, outs);
    for (int x : outs) g.outs.push_back(x);
    g.compact(); return g;
}

// irregular tile: `ni` inputs, `nout` outputs, about `target` AND nodes.  Structure = a real pipeline: a stage is `reg_every` random primitives
// (XOR / MAJ / MUX / AND-OR / AND, local + long-range fan-in) built only from the previous rank's flops (stage 0: the primary inputs); at the end of
// a stage every dangling signal is XOR-folded into `regs_per_rank` flops, so nothing is dead and almost all logic is register-to-register.
inline void irregular_build(GenCtx& C, uint64_t seed, int target, const std::vector<int>& ins, int nout, int reg_every, int regs_per_rank, std::vector<int>& outs) {
    Rng r(seed);
    std::vector<int> pool = ins, fo(ins.size(), 0);
    size_t stage_begin = pool.size();                                         // signals made in the current stage start here
    int ands_est = 0, since_reg = 0;
    auto pick = [&]() {
        uint32_t k = r.u(100); int n = (int)pool.size(), idx;
        if (k < 70) idx = n - 1 - (int)r.u(std::min(n, 48));
        else if (k < 92) idx = n - 1 - (int)r.u(std::min(n, 4096));
        else idx = (int)r.u(n);
        fo[idx]++; int l = pool[idx]; return (r.u(2) ? l ^ 1 : l);
    };
    auto fold_into = [&](int nbuckets, std::vector<int>& dst) {                // XOR-fold the dangling signals of the stage into nbuckets signals
        std::vector<int> acc(nbuckets, -1); int k = 0;
        for (size_t i = stage_begin; i < pool.size(); i++) if (fo[i] == 0) { int b = k++ % nbuckets; acc[b] = acc[b] < 0 ? pool[i] : C.XOR(acc[b], pool[i]); if (acc[b] != pool[i]) ands_est += 3; }
        for (int b = 0; b < nbuckets; b++) if (acc[b] < 0) acc[b] = pool[stage_begin > 0 ? (size_t)r.u((uint32_t)stage_begin) : 0];
        dst = acc;
    };
    for (;;) {
        int kind = r.u(10), x, y, z, res;
        if (kind < 3) { x = pick(); y = pick(); res = C.XOR(x, y); ands_est += 3; }
        else if (kind < 5) { x = pick(); y = pick(); z = pick(); res = C.OR(C.OR(C.AND(x, y), C.AND(x, z)), C.AND(y, z)); ands_est += 5; }
        else if (kind < 7) { x = pick(); y = pick(); z = pick(); res = C.OR(C.AND(x, y), C.AND(x ^ 1, z)); ands_est += 3; }
        else if (kind < 9) { x = pick(); y = pick(); z = pick(); int w = pick(); res = C.OR(C.AND(x, y), C.AND(z, w)); ands_est += 3; }
        else { x = pick(); y = pick(); res = C.AND(x, y); ands_est += 1; }
        pool.push_back(res); fo.push_back(0); since_reg++;
        bool last = ands_est >= target;
        if (since_reg >= reg_every || last) {
            since_reg = 0;
            if (last) {                                                        // final stage -> primary outputs
                std::vector<int> o; fold_into(nout, o);
                for (int v : o) { int q = C.lat(); C.set_next(q, v); outs.push_back(q); }
                return;
            }
            std::vector<int> d; fold_into(regs_per_rank, d);
            std::vector<int> npool; for (int v : d) { int q = C.lat(); C.set_next(q, v); npool.push_back(q); }
            pool = npool; fo.assign(pool.size(), 0); stage_begin = pool.size();
        }
    }
}

inline Aig gen_irregular(uint64_t seed, int target, int ni, int nout, int reg_every = 300, int regs_per_rank = 192) {
    GenCtx cnt; cnt.count_only = true; std::vector<int> d(ni, 2), o; irregular_build(cnt, seed, target, d, nout, reg_every, regs_per_rank, o);
    Aig g; g.reserve((size_t)target + 4096);
    std::vector<int> in(ni); for (int i = 0; i < ni; i++) in[i] = g.new_input();
    for (int j = 0; j < cnt.nlatch; j++) g.new_latch(0);
    GenCtx R; R.g = &g; std::vector<int> outs; irregular_build(R, seed, target, in, nout, reg_every, regs_per_rank, outs);
    for (int x : outs) g.outs.push_back(x);
    // the generator may leave dangling logic: keep it honest by cleaning (dead nodes would never be synthesised anyway)
    g.release_strash();
    Aig c = g.cleanup(); c.release_strash(); c.compact(); return c;
}

}  // namespace evo
