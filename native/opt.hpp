// opt.hpp -- AIG optimisation passes (ports of evohdl/eda/opt.py): cut enumeration, DAG-aware rewriting, balancing, resubstitution.
#pragma once
#include <algorithm>
#include <array>
#include <cstdint>
#include <functional>
#include <numeric>
#include <vector>
#include "aig.hpp"
#include "tt.hpp"

namespace evo {

struct Cut {
    uint8_t n = 0;
    int32_t v[6] = {0, 0, 0, 0, 0, 0};
};
inline bool cut_less(const Cut& a, const Cut& b) {
    if (a.n != b.n) return a.n < b.n;
    for (int i = 0; i < a.n; i++) if (a.v[i] != b.v[i]) return a.v[i] < b.v[i];
    return false;
}
inline bool cut_eq(const Cut& a, const Cut& b) {
    if (a.n != b.n) return false;
    for (int i = 0; i < a.n; i++) if (a.v[i] != b.v[i]) return false;
    return true;
}
inline bool cut_subset(const Cut& a, const Cut& b) {      // a subset of b (both sorted)
    int i = 0, j = 0;
    while (i < a.n && j < b.n) {
        if (a.v[i] == b.v[j]) { i++; j++; }
        else if (a.v[i] > b.v[j]) j++;
        else return false;
    }
    return i == a.n;
}
inline bool cut_union(const Cut& a, const Cut& b, int k, Cut& out) {
    int i = 0, j = 0, n = 0;
    while (i < a.n || j < b.n) {
        int x;
        if (j >= b.n || (i < a.n && a.v[i] < b.v[j])) x = a.v[i++];
        else if (i >= a.n || b.v[j] < a.v[i]) x = b.v[j++];
        else { x = a.v[i]; i++; j++; }
        if (n >= k) return false;
        out.v[n++] = x;
    }
    out.n = (uint8_t)n;
    return true;
}

struct CutSet {
    std::vector<Cut> pool;
    std::vector<int> start, cnt;
};

inline void enumerate_cuts(const Aig& g, int k, int max_cuts, CutSet& cs) {
    int n = g.size();
    cs.pool.clear(); cs.pool.reserve((size_t)n * 4);
    cs.start.assign(n, 0); cs.cnt.assign(n, 0);
    cs.start[0] = 0; cs.cnt[0] = 1; cs.pool.push_back(Cut{});
    std::vector<Cut> found, keep;
    for (int v = 1; v < n; v++) {
        cs.start[v] = (int)cs.pool.size();
        if (g.kd(v) != K_A) { Cut c; c.n = 1; c.v[0] = v; cs.pool.push_back(c); cs.cnt[v] = 1; continue; }
        int a = g.f0[v] >> 1, b = g.f1[v] >> 1;
        found.clear();
        { Cut c; c.n = 1; c.v[0] = v; found.push_back(c); }
        for (int i = 0; i < cs.cnt[a]; i++)
            for (int j = 0; j < cs.cnt[b]; j++) {
                Cut u;
                if (cut_union(cs.pool[cs.start[a] + i], cs.pool[cs.start[b] + j], k, u)) found.push_back(u);
            }
        std::sort(found.begin(), found.end(), cut_less);
        found.erase(std::unique(found.begin(), found.end(), cut_eq), found.end());
        keep.clear();
        for (const Cut& c : found) {
            bool dom = false;
            for (const Cut& o : keep) if (cut_subset(o, c)) { dom = true; break; }
            if (!dom) keep.push_back(c);
        }
        int nk = std::min((int)keep.size(), max_cuts);
        for (int i = 0; i < nk; i++) cs.pool.push_back(keep[i]);
        cs.cnt[v] = nk;
    }
}

// scratch space shared by cone_tt / mffc / alive
struct Scratch {
    std::vector<uint64_t> memo; std::vector<uint32_t> mst; uint32_t mcur = 0;
    std::vector<int32_t> cnt; std::vector<uint32_t> cst; uint32_t ccur = 0;
    std::vector<uint32_t> seen; uint32_t scur = 0;
    std::vector<uint32_t> img; uint32_t icur = 0;
    void fit(int n) {
        if ((int)memo.size() < n) { memo.resize(n); mst.resize(n, 0); cnt.resize(n); cst.resize(n, 0); }
    }
    void fit_new(int n) {
        if ((int)seen.size() < n + 64) { seen.resize(n * 2 + 64, 0); img.resize(n * 2 + 64, 0); }
    }
};

inline uint64_t cone_tt(const Aig& g, int v, const Cut& cut, Scratch& S) {
    int m = cut.n;
    uint64_t full = FULLm(m);
    S.mcur++;
    auto setm = [&](int x, uint64_t t) { S.memo[x] = t; S.mst[x] = S.mcur; };
    setm(0, 0);
    for (int i = 0; i < m; i++) setm(cut.v[i], VPm(m, i));
    std::vector<int> st; st.push_back(v);
    while (!st.empty()) {
        int x = st.back();
        if (S.mst[x] == S.mcur) { st.pop_back(); continue; }
        int a = g.f0[x] >> 1, b = g.f1[x] >> 1;
        bool need = false;
        if (S.mst[a] != S.mcur) { st.push_back(a); need = true; }
        if (S.mst[b] != S.mcur) { st.push_back(b); need = true; }
        if (need) continue;
        uint64_t va = S.memo[a] ^ ((g.f0[x] & 1) ? full : 0);
        uint64_t vb = S.memo[b] ^ ((g.f1[x] & 1) ? full : 0);
        setm(x, va & vb);
        st.pop_back();
    }
    return S.memo[v];
}

// maximum fanout-free cone of v w.r.t. the cut: returns size incl. v, fills `dead` (nodes other than v that die)
inline int mffc(const Aig& g, int v, const Cut& cut, const std::vector<int>& fan, Scratch& S, std::vector<int>& dead) {
    dead.clear();
    S.ccur++;
    static thread_local std::vector<int> stack;
    stack.clear(); stack.push_back(v);
    while (!stack.empty()) {
        int x = stack.back(); stack.pop_back();
        for (int side = 0; side < 2; side++) {
            int f = (side ? g.f1[x] : g.f0[x]) >> 1;
            bool leaf = false;
            for (int i = 0; i < cut.n; i++) if (cut.v[i] == f) { leaf = true; break; }
            if (leaf || g.kd(f) != K_A) continue;
            int c = (S.cst[f] == S.ccur ? S.cnt[f] : fan[f]) - 1;
            S.cnt[f] = c; S.cst[f] = S.ccur;
            if (c == 0) { dead.push_back(f); stack.push_back(f); }
        }
    }
    return 1 + (int)dead.size();
}

// how many images of to-be-replaced old nodes stay alive because the candidate structure reuses them
inline int alive_count(const Aig& n, int lit, int mark, Scratch& S) {
    S.scur++;
    static thread_local std::vector<int> stack, seenl;
    stack.clear(); seenl.clear(); stack.push_back(lit >> 1);
    while (!stack.empty()) {
        int w = stack.back(); stack.pop_back();
        if (S.seen[w] == S.scur || n.kd(w) != K_A) continue;
        if (w >= mark || S.img[w] == S.icur) {
            S.seen[w] = S.scur; seenl.push_back(w);
            stack.push_back(n.f0[w] >> 1); stack.push_back(n.f1[w] >> 1);
        }
    }
    int c = 0;
    for (int w : seenl) c += (w < mark);
    return c;
}

struct Prep {
    int n = 0;
    int tree[8];
    int neg[8];
};
inline void prepare(uint64_t tt, int m, bool shannon, Prep& P) {
    TreeArena& A = arena();
    uint64_t full = FULLm(m);
    P.n = 0;
    if (tt == 0 || tt == full) { P.tree[0] = A.cst(tt == full ? 1 : 0); P.neg[0] = 0; P.n = 1; return; }
    if (shannon) {
        int sup[6]; int ns = support_list(tt, m, sup);
        for (int s = 0; s < ns; s++) { P.tree[P.n] = shannon_tree(tt, m, sup[s]); P.neg[P.n++] = 0; }
    }
    auto on = isop_cubes(tt, tt, m);
    P.tree[P.n] = factor_tree(on, m); P.neg[P.n++] = 0;
    auto off = isop_cubes(tt ^ full, tt ^ full, m);
    P.tree[P.n] = factor_tree(off, m); P.neg[P.n++] = 1;
}

inline void finish_pass(const Aig& old, Aig& n, const std::vector<int>& m, Aig& out) {
    n.finish_map(old, m);
    n.release_strash();
    out = n.cleanup();
}

inline Aig rewrite(const Aig& old, int k = 4, int max_cuts = 8, bool shannon = true, bool zero_gain = false) {
    TreeArena& A = arena();
    if (A.T.size() > 1500000) A.reset();
    Aig n; std::vector<int> m;
    n.copy_interface(old, m);
    CutSet cs; enumerate_cuts(old, k, max_cuts, cs);
    int N = old.size();
    std::vector<int> fan(N, 0);
    for (int v = 1; v < N; v++) if (old.kd(v) == K_A) { fan[old.f0[v] >> 1]++; fan[old.f1[v] >> 1]++; }
    { std::vector<int> r; old.roots(r); for (int l : r) fan[l >> 1]++; }
    Scratch S; S.fit(N);
    std::vector<int> dead;
    for (int v = 1; v < N; v++) {
        if (old.kd(v) != K_A) continue;
        int a = old.f0[v], b = old.f1[v];
        int la = m[a >> 1] ^ (a & 1), lb = m[b >> 1] ^ (b & 1);
        bool has = false; int bgain = 0, bnegcost = 0, btree = 0, bneg = 0; int bleaves[6];
        for (int ci = 0; ci < cs.cnt[v]; ci++) {
            const Cut& cut = cs.pool[cs.start[v] + ci];
            if (cut.n < 2) continue;
            int Sz = mffc(old, v, cut, fan, S, dead);
            if (Sz <= 1) continue;
            uint64_t tt = cone_tt(old, v, cut, S);
            int leaves[6];
            for (int i = 0; i < cut.n; i++) leaves[i] = m[cut.v[i]];
            S.fit_new(n.size() + 4096);
            S.icur++;
            for (int x : dead) S.img[m[x] >> 1] = S.icur;
            Prep P; prepare(tt, cut.n, shannon, P);
            for (int c = 0; c < P.n; c++) {
                int mark = n.checkpoint();
                int lit = eval_tree(n, P.tree[c], leaves) ^ P.neg[c];
                int cost = n.size() - mark;
                S.fit_new(n.size());
                int alive = cost < Sz ? alive_count(n, lit, mark, S) : Sz;
                n.rollback(mark);
                int gain = Sz - (alive + cost);
                if ((gain > 0 || (zero_gain && gain == 0 && cost > 0)) &&
                    (!has || gain > bgain || (gain == bgain && -cost > bnegcost))) {
                    has = true; bgain = gain; bnegcost = -cost; btree = P.tree[c]; bneg = P.neg[c];
                    for (int i = 0; i < cut.n; i++) bleaves[i] = leaves[i];
                }
            }
        }
        if (!has) m[v] = n.AND(la, lb);
        else m[v] = eval_tree(n, btree, bleaves) ^ bneg;
    }
    Aig out; finish_pass(old, n, m, out);
    return out;
}

inline Aig balance(const Aig& old) {
    int N = old.size();
    std::vector<int> fan(N, 0);
    for (int v = 1; v < N; v++) if (old.kd(v) == K_A) { fan[old.f0[v] >> 1]++; fan[old.f1[v] >> 1]++; }
    { std::vector<int> r; old.roots(r); for (int l : r) fan[l >> 1]++; }
    Aig n; std::vector<int> m; n.copy_interface(old, m);
    std::vector<int> lv(n.size() + 64, 0);
    auto level = [&](int lit) { int v = lit >> 1; return v < (int)lv.size() ? lv[v] : 0; };
    auto new_and = [&](int x, int y) {
        int r = n.AND(x, y);
        if ((size_t)(r >> 1) >= lv.size() || (size_t)n.size() > lv.size()) lv.resize(n.size() + 64, 0);
        if (n.kd(r >> 1) == K_A) lv[r >> 1] = 1 + std::max(level(x), level(y));
        return r;
    };
    std::vector<int> leaves, stack, mapped;
    for (int v = 1; v < N; v++) {
        if (old.kd(v) != K_A) continue;
        leaves.clear(); stack.clear();
        // collect(v<<1, root=True): pre-order over f0 then f1
        stack.push_back(-(v << 1) - 1);   // negative marks "root" entry
        while (!stack.empty()) {
            int e = stack.back(); stack.pop_back();
            bool root = e < 0; int lit = root ? -(e + 1) : e;
            int x = lit >> 1;
            if (!(lit & 1) && old.kd(x) == K_A && (root || fan[x] == 1)) {
                stack.push_back(old.f1[x]); stack.push_back(old.f0[x]);
            } else leaves.push_back(lit);
        }
        mapped.clear();
        for (int x : leaves) mapped.push_back(m[x >> 1] ^ (x & 1));
        std::sort(mapped.begin(), mapped.end());
        mapped.erase(std::unique(mapped.begin(), mapped.end()), mapped.end());
        std::stable_sort(mapped.begin(), mapped.end(), [&](int p, int q) { return level(p) < level(q); });
        bool contra = false;
        for (int l : mapped) if (std::find(mapped.begin(), mapped.end(), l ^ 1) != mapped.end()) { contra = true; break; }
        if (contra) { m[v] = 0; continue; }
        while (mapped.size() > 1) {
            int x = mapped[0], y = mapped[1];
            int r = new_and(x, y);
            std::vector<int> rest(mapped.begin() + 2, mapped.end());
            rest.push_back(r);
            std::stable_sort(rest.begin(), rest.end(), [&](int p, int q) { return level(p) < level(q); });
            mapped.swap(rest);
        }
        m[v] = mapped.empty() ? 1 : mapped[0];
    }
    Aig out; finish_pass(old, n, m, out);
    return out;
}

// ---------------------------------------------------------------- resubstitution (windows up to 8 leaves => 256-bit tables)
struct TT { uint64_t w[4]; };
struct TTCtx {
    int nv = 0, nw = 1; TT full{};
    void init(int nvars) {
        nv = nvars; nw = nv <= 6 ? 1 : (1 << (nv - 6));
        for (int i = 0; i < 4; i++) full.w[i] = 0;
        full.w[0] = FULLm(std::min(nv, 6));
        for (int i = 1; i < nw; i++) full.w[i] = ~0ull;
    }
    TT var(int i) const {
        TT t{};
        for (int j = 0; j < nw; j++) {
            if (i < 6) t.w[j] = VP6[i] & full.w[j];
            else t.w[j] = ((j >> (i - 6)) & 1) ? ~0ull : 0ull;
        }
        return t;
    }
    TT cmp(const TT& a) const { TT t{}; for (int j = 0; j < nw; j++) t.w[j] = a.w[j] ^ full.w[j]; return t; }
    TT land(const TT& a, const TT& b) const { TT t{}; for (int j = 0; j < nw; j++) t.w[j] = a.w[j] & b.w[j]; return t; }
    TT lor(const TT& a, const TT& b) const { TT t{}; for (int j = 0; j < nw; j++) t.w[j] = a.w[j] | b.w[j]; return t; }
    bool eq(const TT& a, const TT& b) const { for (int j = 0; j < nw; j++) if (a.w[j] != b.w[j]) return false; return true; }
    bool sub(const TT& a, const TT& b) const { for (int j = 0; j < nw; j++) if (a.w[j] & ~b.w[j]) return false; return true; }   // a subset of b
};

inline Aig resub(const Aig& old, int K = 8, int max_div = 48, bool zero_only = false, bool extended = false) {
    Aig n; std::vector<int> m; n.copy_interface(old, m);
    int N = old.size();
    std::vector<int> fan(N, 0), fo_start(N + 1, 0), fo_list;
    for (int v = 1; v < N; v++) if (old.kd(v) == K_A) { fan[old.f0[v] >> 1]++; fan[old.f1[v] >> 1]++; }
    { std::vector<int> cntf(N, 0);
      for (int v = 1; v < N; v++) if (old.kd(v) == K_A) { cntf[old.f0[v] >> 1]++; cntf[old.f1[v] >> 1]++; }
      for (int i = 0; i < N; i++) fo_start[i + 1] = fo_start[i] + cntf[i];
      fo_list.resize(fo_start[N]);
      std::vector<int> pos(fo_start.begin(), fo_start.end() - 1);
      for (int v = 1; v < N; v++) if (old.kd(v) == K_A) { fo_list[pos[old.f0[v] >> 1]++] = v; fo_list[pos[old.f1[v] >> 1]++] = v; } }
    { std::vector<int> r; old.roots(r); for (int l : r) fan[l >> 1]++; }
    std::vector<int> level = old.levels();
    Scratch S; S.fit(N);
    std::vector<int> dead;
    std::vector<uint32_t> dstamp(N, 0), deadstamp(N, 0), tstamp(N, 0); std::vector<int> tidx(N, 0);
    uint32_t cur = 0;
    std::vector<TT> tts;
    for (int v = 1; v < N; v++) {
        if (old.kd(v) != K_A) continue;
        int a = old.f0[v], b = old.f1[v];
        int la = m[a >> 1] ^ (a & 1), lb = m[b >> 1] ^ (b & 1);
        bool done = false;
        // reconvergence-driven cut
        std::vector<int> leaves{v}, cone;
        while (true) {
            int best = -1, bestc = 1000000000;
            for (int x : leaves) {
                if (old.kd(x) != K_A) continue;
                int p = old.f0[x] >> 1, q = old.f1[x] >> 1;
                int cp = (std::find(leaves.begin(), leaves.end(), p) == leaves.end());
                int cq = (std::find(leaves.begin(), leaves.end(), q) == leaves.end());
                int cost = cp + cq - 1;
                if (cost < bestc || (cost == bestc && best >= 0 && x > best)) { best = x; bestc = cost; }
            }
            if (best < 0 || (int)leaves.size() + bestc > K) break;
            leaves.erase(std::find(leaves.begin(), leaves.end(), best));
            cone.push_back(best);
            for (int s = 0; s < 2; s++) {
                int f = (s ? old.f1[best] : old.f0[best]) >> 1;
                if (std::find(leaves.begin(), leaves.end(), f) == leaves.end()) leaves.push_back(f);
            }
        }
        if (cone.size() >= 2) {
            Cut fake; fake.n = 0;   // mffc needs a cut: build leaf set test via stamps instead
            // MFFC w.r.t. `leaves` (set semantic)
            dead.clear(); S.ccur++;
            std::vector<int> stack{v};
            while (!stack.empty()) {
                int x = stack.back(); stack.pop_back();
                for (int side = 0; side < 2; side++) {
                    int f = (side ? old.f1[x] : old.f0[x]) >> 1;
                    if (std::find(leaves.begin(), leaves.end(), f) != leaves.end() || old.kd(f) != K_A) continue;
                    int c = (S.cst[f] == S.ccur ? S.cnt[f] : fan[f]) - 1;
                    S.cnt[f] = c; S.cst[f] = S.ccur;
                    if (c == 0) { dead.push_back(f); stack.push_back(f); }
                }
            }
            int Sz = 1 + (int)dead.size();
            if (Sz >= 2 || extended) {
                std::vector<int> ll = leaves; std::sort(ll.begin(), ll.end());
                int nv = (int)ll.size();
                TTCtx C; C.init(nv);
                cur++;
                tts.clear();
                auto set_tt = [&](int x, const TT& t) { tstamp[x] = cur; tidx[x] = (int)tts.size(); tts.push_back(t); };
                auto get_tt = [&](auto&& self, int x) -> TT {
                    if (tstamp[x] == cur) return tts[tidx[x]];
                    int fa = old.f0[x], fb = old.f1[x];
                    TT ta = self(self, fa >> 1), tb = self(self, fb >> 1);
                    if (fa & 1) ta = C.cmp(ta);
                    if (fb & 1) tb = C.cmp(tb);
                    TT r = C.land(ta, tb);
                    set_tt(x, r);
                    return r;
                };
                { TT z{}; set_tt(0, z); }
                for (int i = 0; i < nv; i++) set_tt(ll[i], C.var(i));
                TT tv = get_tt(get_tt, v);
                for (int x : dead) deadstamp[x] = cur;
                std::vector<int> divs;
                for (int x : ll) if (x != v && deadstamp[x] != cur) divs.push_back(x);
                for (int x : cone) if (x != v && deadstamp[x] != cur) divs.push_back(x);
                for (int x : divs) dstamp[x] = cur;
                dstamp[v] = cur;
                size_t frontier = divs.size();
                for (size_t i = 0; i < (extended ? divs.size() : frontier); i++) {
                    int x = divs[i];
                    for (int q = fo_start[x]; q < fo_start[x + 1]; q++) {
                        if (extended && (int)divs.size() >= max_div * 2) break;
                        int y = fo_list[q];
                        if (dstamp[y] == cur || deadstamp[y] == cur || y >= v || (int)divs.size() >= max_div * 2) continue;
                        if (dstamp[old.f0[y] >> 1] == cur && dstamp[old.f1[y] >> 1] == cur && y != v) {
                            divs.push_back(y); dstamp[y] = cur; get_tt(get_tt, y);
                        }
                    }
                }
                std::stable_sort(divs.begin(), divs.end(), [&](int p, int q) { return level[p] > level[q]; });
                if ((int)divs.size() > max_div) divs.resize(max_div);
                struct L { int x, ph; TT t; };
                std::vector<L> lits;
                for (int x : divs) { TT t = get_tt(get_tt, x); lits.push_back({x, 0, t}); lits.push_back({x, 1, C.cmp(t)}); }
                // best: gain, cost, kind, payload
                bool hasb = false; int bgain = 0, bcost = 0, bkind = 0, bflip = 0;
                int bx[3] = {0, 0, 0}, bp[3] = {0, 0, 0};
                auto consider = [&](int cost, int kind, int flip, int x1, int p1, int x2, int p2, int x3, int p3) {
                    int gain = Sz - cost;
                    if (gain > 0 && (!hasb || gain > bgain || (gain == bgain && -cost > -bcost))) {
                        hasb = true; bgain = gain; bcost = cost; bkind = kind; bflip = flip;
                        bx[0] = x1; bp[0] = p1; bx[1] = x2; bp[1] = p2; bx[2] = x3; bp[2] = p3;
                    }
                };
                for (int side = 0; side < 2; side++) {
                    TT target = side ? C.cmp(tv) : tv; int flip = side;
                    if (extended && C.eq(target, TT{})) consider(0, 3, flip, 0, 0, 0, 0, 0, 0);
                    for (const L& l : lits) if (C.eq(l.t, target)) consider(0, 0, flip, l.x, l.ph, 0, 0, 0, 0);
                    if (zero_only || Sz == 1 || (extended && hasb && bcost == 0)) continue;
                    std::vector<const L*> cover;
                    for (const L& l : lits) if (C.sub(target, l.t)) cover.push_back(&l);
                    for (size_t i = 0; i < cover.size(); i++)
                        for (size_t j = i + 1; j < cover.size(); j++)
                            if (cover[i]->x != cover[j]->x && C.eq(C.land(cover[i]->t, cover[j]->t), target))
                                consider(1, 1, flip, cover[i]->x, cover[i]->ph, cover[j]->x, cover[j]->ph, 0, 0);
                    if (extended && (Sz == 2 || (hasb && bcost <= 1))) continue;
                    for (const L* c1 : cover) {
                        const TT& care = c1->t;
                        std::vector<const L*> xs;
                        for (const L& l : lits) {
                            TT lc = C.land(l.t, care);
                            if (C.sub(lc, target) && l.x != c1->x) xs.push_back(&l);
                        }
                        TT tcare = C.land(target, care);
                        for (size_t i = 0; i < xs.size(); i++)
                            for (size_t j = i + 1; j < xs.size(); j++) {
                                if (xs[i]->x == xs[j]->x) continue;
                                TT u = C.lor(xs[i]->t, xs[j]->t);
                                if (C.eq(C.land(u, care), tcare) && C.eq(C.land(C.land(u, c1->t), target), target))
                                    consider(2, 2, flip, c1->x, c1->ph, xs[i]->x, xs[i]->ph, xs[j]->x, xs[j]->ph);
                            }
                    }
                }
                if (hasb) {
                    auto img = [&](int x, int ph) { return m[x] ^ ph; };
                    if (bkind == 0) m[v] = img(bx[0], bp[0]) ^ bflip;
                    else if (bkind == 1) m[v] = n.AND(img(bx[0], bp[0]), img(bx[1], bp[1])) ^ bflip;
                    else if (bkind == 2) { int o = n.OR(img(bx[1], bp[1]), img(bx[2], bp[2])); m[v] = n.AND(img(bx[0], bp[0]), o) ^ bflip; }
                    else m[v] = bflip;
                    done = true;
                }
            }
        }
        if (!done) m[v] = n.AND(la, lb);
    }
    Aig out; finish_pass(old, n, m, out);
    return out;
}

}  // namespace evo
