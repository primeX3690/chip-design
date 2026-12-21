// fraig.hpp -- functional reduction by random simulation + SAT proof, and the optimize() script driver.
#pragma once
#include <array>
#include <cstdint>
#include <map>
#include <unordered_map>
#include "aig.hpp"
#include "opt.hpp"
#include "sat.hpp"

namespace evo {

struct Sig { uint64_t w[4]; bool operator==(const Sig& o) const { return !memcmp(w, o.w, sizeof(w)); } };
struct SigHash { size_t operator()(const Sig& s) const { return (size_t)((s.w[0] * 0x9E3779B97F4A7C15ull) ^ (s.w[1] * 0xC2B2AE3D27D4EB4Full) ^ (s.w[2] * 0x165667B19E3779F9ull) ^ s.w[3]); } };

inline uint64_t xorshift(uint64_t& s) { s ^= s << 13; s ^= s >> 7; s ^= s << 17; return s; }

// Prove literal x == literal y (combinational, latch outputs / inputs free). Cones follow `repl` (already merged nodes).
// Returns 1 = proved equal, 0 = differs or unknown.
struct SweepCtx {
    const Aig* g;
    std::vector<int>* repl;       // var -> replacement literal or -1
    int resolve(int lit) const {
        while (true) { int r = (*repl)[lit >> 1]; if (r < 0) return lit; lit = r ^ (lit & 1); }
    }
};

// Prove literal x == literal y. Returns 1 = proved equal, 0 = proved different (cex filled if requested), 2 = unknown.
// Windows of growing depth (cut nodes become free variables = relaxation: UNSAT proves equality, SAT only counts when nothing
// was cut); the last stage uses the whole cone and `conflict_limit`.
inline int prove_equal(const Aig& g, std::vector<int>& repl, int x, int y, long conflict_limit, int max_cone,
                       std::vector<int>& mapv, std::vector<uint32_t>& mark, uint32_t& cur, std::vector<int>* cex = nullptr) {
    auto resolve = [&](int lit) { while (true) { int r = repl[lit >> 1]; if (r < 0) return lit; lit = r ^ (lit & 1); } };
    x = resolve(x); y = resolve(y);
    if (x == y) return 1;
    if (x == (y ^ 1)) return 0;
    static const int depths[3] = {3, 8, -1};
    for (int stage = 0; stage < 3; stage++) {
        int depth = depths[stage];
        long lim = stage == 0 ? 100 : stage == 1 ? 400 : conflict_limit;
        cur++;
        std::vector<int> nodes, frontier{x >> 1, y >> 1}, nxt;
        bool trunc = false;
        for (int v : frontier) if (v) { if (mark[v] != cur) { mark[v] = cur; } }
        std::vector<uint8_t> expanded;
        int d = 0;
        std::vector<int> exp_nodes;
        std::vector<int> seen_list;
        // level-by-level expansion
        std::vector<int> cur_level;
        for (int v : frontier) cur_level.push_back(v);
        std::sort(cur_level.begin(), cur_level.end()); cur_level.erase(std::unique(cur_level.begin(), cur_level.end()), cur_level.end());
        bool too_big = false;
        while (!cur_level.empty()) {
            nxt.clear();
            for (int v : cur_level) {
                if (v == 0) continue;
                nodes.push_back(v);
                if (g.kd(v) == K_A) {
                    if (depth >= 0 && d >= depth) { trunc = true; continue; }
                    exp_nodes.push_back(v);
                    for (int s2 = 0; s2 < 2; s2++) {
                        int f = resolve(s2 ? g.f1[v] : g.f0[v]) >> 1;
                        if (f && mark[f] != cur) { mark[f] = cur; nxt.push_back(f); }
                    }
                }
            }
            if ((int)nodes.size() > max_cone) { too_big = true; break; }
            cur_level.swap(nxt); d++;
        }
        if (too_big) { if (stage < 2) continue; return 2; }
        std::vector<char> is_exp; // expanded flag by position via mapv trick
        for (size_t i = 0; i < nodes.size(); i++) mapv[nodes[i]] = (int)i;
        Sat S((int)nodes.size() + 1);
        int cvar = (int)nodes.size();
        S.add_clause({2 * cvar + 1});
        auto L = [&](int lit) { int v = lit >> 1; return 2 * (v == 0 ? cvar : mapv[v]) + (lit & 1); };
        for (int v : exp_nodes) {
            int fa = resolve(g.f0[v]), fb = resolve(g.f1[v]);
            int a = L(fa), b = L(fb), o = 2 * mapv[v];
            S.add_clause({o ^ 1, a}); S.add_clause({o ^ 1, b}); S.add_clause({o, a ^ 1, b ^ 1});
        }
        int a = L(x), b = L(y);
        S.add_clause({a, b}); S.add_clause({a ^ 1, b ^ 1});          // a xor b
        Sat::Result r = S.solve(lim);
        if (r == Sat::UNSAT) return 1;
        if (r == Sat::SAT && !trunc) {
            if (cex) {
                cex->assign(g.size(), 0);
                for (int v : nodes) if (g.kd(v) == K_I || g.kd(v) == K_L) (*cex)[v] = S.model_value(mapv[v]) == 1;
            }
            return 0;
        }
        if (stage == 2) return 2;
    }
    return 2;
}

inline int sweep_classes(const Aig& old, std::vector<int>& repl, long conflict_limit = 400, int max_checks = 200000, int max_cone = 3000, uint64_t seed = 88172645463325252ull) {
    int N = old.size();
    std::vector<Sig> sig(N);
    uint64_t rs = seed;
    for (int v = 0; v < N; v++) {
        Sig s{};
        if (old.kd(v) == K_I || old.kd(v) == K_L) for (int k = 0; k < 4; k++) s.w[k] = xorshift(rs);
        sig[v] = s;
    }
    for (int v = 1; v < N; v++) {
        if (old.kd(v) != K_A) continue;
        int a = old.f0[v], b = old.f1[v];
        for (int k = 0; k < 4; k++) {
            uint64_t x = sig[a >> 1].w[k] ^ ((a & 1) ? ~0ull : 0), y = sig[b >> 1].w[k] ^ ((b & 1) ? ~0ull : 0);
            sig[v].w[k] = x & y;
        }
    }
    std::unordered_map<Sig, std::vector<int>, SigHash> reps;      // canonical signature -> representative literals
    repl.assign(N, -1);
    std::vector<int> mapv(N, 0); std::vector<uint32_t> mark(N, 0); uint32_t cur = 0;
    int checks = 0;
    auto canon = [&](const Sig& s, bool& flipped) { Sig c = s; flipped = (s.w[0] & 1); if (flipped) for (int k = 0; k < 4; k++) c.w[k] = ~c.w[k]; return c; };
    { Sig z{}; reps[z].push_back(0); }                        // constant class (literal 0 = FALSE)
    for (int v = 1; v < N; v++) {
        bool fl; Sig key = canon(sig[v], fl);
        if (old.kd(v) != K_A) { reps[key].push_back(v * 2); continue; }
        auto& cands = reps[key];
        bool merged = false;
        for (int rl : cands) {
            if (checks >= max_checks) break;
            int rv = rl >> 1;
            Sig rs2 = sig[rv];
            if (rl & 1) for (int k = 0; k < 4; k++) rs2.w[k] = ~rs2.w[k];
            int phase = (sig[v] == rs2) ? 0 : 1;
            int target = rl ^ phase;
            checks++;
            if (prove_equal(old, repl, v * 2, target, conflict_limit, max_cone, mapv, mark, cur) == 1) {
                int r = target;
                while (repl[r >> 1] >= 0) r = repl[r >> 1] ^ (r & 1);
                repl[v] = r; merged = true; break;
            }
        }
        if (!merged) cands.push_back(v * 2);
    }
    return checks;
}

inline Aig fraig(const Aig& old, int nsim_words = 4, long conflict_limit = 400, int max_checks = 200000, int max_cone = 3000, uint64_t seed = 88172645463325252ull) {
    int N = old.size();
    std::vector<int> repl;
    sweep_classes(old, repl, conflict_limit, max_checks, max_cone, seed);
    Aig n; std::vector<int> m; n.copy_interface(old, m);
    for (int v = 1; v < N; v++) {
        if (old.kd(v) != K_A) continue;
        if (repl[v] >= 0) { int r = repl[v]; m[v] = m[r >> 1] ^ (r & 1); }
        else { int a = old.f0[v], b = old.f1[v]; m[v] = n.AND(m[a >> 1] ^ (a & 1), m[b >> 1] ^ (b & 1)); }
    }
    Aig out; finish_pass(old, n, m, out);
    return out.num_ands_all() <= old.num_ands_all() ? out : old;
}


// Combinational equivalence of two canonical AIGs with identical interface order (inputs, latches, outputs).
// Latch outputs are free variables; latch next-state functions are compared like outputs (matched-state check).
// returns 1 equivalent, 0 different (cex = value per input var then per latch var), 2 unknown. stats: [merged_checks, sat_calls]
inline int cec(const Aig& a, const Aig& b, long conflict_limit, std::vector<int>& cex, long* stats) {
    Aig u; std::vector<int> ma, mb;
    u.copy_interface(a, ma);
    mb.assign(b.size(), 0);
    for (int i = 0; i < b.ni + b.nl; i++) mb[1 + i] = ma[1 + i];
    auto imp = [&](const Aig& g, std::vector<int>& m) {
        for (int v = 1; v < g.size(); v++)
            if (g.kd(v) == K_A) m[v] = u.AND(m[g.f0[v] >> 1] ^ (g.f0[v] & 1), m[g.f1[v] >> 1] ^ (g.f1[v] & 1));
    };
    imp(a, ma); imp(b, mb);
    std::vector<std::pair<int, int>> pairs;
    for (size_t i = 0; i < a.outs.size(); i++) pairs.push_back({ma[a.outs[i] >> 1] ^ (a.outs[i] & 1), mb[b.outs[i] >> 1] ^ (b.outs[i] & 1)});
    for (int j = 0; j < a.nl; j++) if (a.nexts[j] >= 0 && b.nexts[j] >= 0)
        pairs.push_back({ma[a.nexts[j] >> 1] ^ (a.nexts[j] & 1), mb[b.nexts[j] >> 1] ^ (b.nexts[j] & 1)});
    std::vector<std::pair<int, int>> todo;
    for (auto& p : pairs) if (p.first != p.second) todo.push_back(p);
    stats[0] = stats[1] = 0;
    if (todo.empty()) return 1;
    // mark only the logic below the open pairs as the sweep domain by sweeping the whole union (cheap relative to the proofs)
    std::vector<int> repl;
    long checks = sweep_classes(u, repl, 400, 400000, 4000);
    stats[0] = checks;
    std::vector<int> mapv(u.size(), 0); std::vector<uint32_t> mark(u.size(), 0); uint32_t cur = 0;
    auto resolve = [&](int lit) { while (true) { int r = repl[lit >> 1]; if (r < 0) return lit; lit = r ^ (lit & 1); } };
    int unknown = 0;
    for (auto& p : todo) {
        int x = resolve(p.first), y = resolve(p.second);
        if (x == y) continue;
        stats[1]++;
        std::vector<int> c;
        int pr = prove_equal(u, repl, x, y, conflict_limit, 1 << 30, mapv, mark, cur, &c);
        if (pr == 1) continue;
        if (pr == 0 && !c.empty()) { cex.assign(c.begin() + 1, c.begin() + 1 + u.ni + u.nl); return 0; }
        if (pr == 0) return 0;
        unknown = 1;
    }
    return unknown ? 2 : 1;
}

inline Aig optimize(const Aig& in, int effort = 2, int rounds = 3, double min_gain = 0.003) {
    Aig best = in.cleanup();
    best.release_strash();
    Aig cur = best;
    auto better = [&](const Aig& c, const Aig& b) {
        int ca = c.num_ands_all(), ba = b.num_ands_all();
        return ca < ba || (ca == ba && c.depth() < b.depth());
    };
    enum Step { BAL, RW, RF6, RESUB, RWZ, RF6Z, FRAIG };
    std::vector<Step> script;
    if (effort >= 2) script = {BAL, RW, RF6, RESUB, BAL, RW, RWZ, BAL, RF6Z, RWZ, RESUB, BAL, FRAIG};
    else script = {RW, RF6, RESUB, BAL, FRAIG};
    for (int r = 0; r < rounds; r++) {
        int pa = cur.num_ands_all(), pd = cur.depth();
        for (Step s : script) {
            switch (s) {
                case BAL: cur = balance(cur); break;
                case RW: cur = rewrite(cur, 4, 8, true, false); break;
                case RF6: cur = rewrite(cur, 6, 5, false, false); break;
                case RESUB: cur = resub(cur, 8, 48, false, effort >= 2); break;
                case RWZ: cur = rewrite(cur, 4, 8, true, true); break;
                case RF6Z: cur = rewrite(cur, 6, 5, false, true); break;
                case FRAIG: cur = fraig(cur); break;
            }
            cur.release_strash();
            if (better(cur, best)) best = cur;
        }
        int ca = cur.num_ands_all(), cd = cur.depth();
        if (ca > pa || (ca == pa && cd >= pd)) break;
        if ((double)(pa - ca) <= min_gain * pa && cd >= pd) break;
    }
    return best;
}

}  // namespace evo
