// tt.hpp -- truth tables up to 6 variables in one uint64, ISOP (Minato-Morreale), algebraic factoring, Shannon recipes.
#pragma once
#include <cstdint>
#include <string>
#include <unordered_map>
#include <vector>
#include "aig.hpp"

namespace evo {

static const uint64_t VP6[6] = {0xAAAAAAAAAAAAAAAAull, 0xCCCCCCCCCCCCCCCCull, 0xF0F0F0F0F0F0F0F0ull,
                                0xFF00FF00FF00FF00ull, 0xFFFF0000FFFF0000ull, 0xFFFFFFFF00000000ull};
inline uint64_t FULLm(int m) { return m >= 6 ? ~0ull : ((1ull << (1 << m)) - 1ull); }
inline uint64_t VPm(int m, int i) { return VP6[i] & FULLm(m); }
inline uint64_t NVm(int m, int i) { return FULLm(m) ^ VPm(m, i); }

inline uint64_t cofactor(uint64_t tt, int m, int i, int val) {
    int sh = 1 << i;
    if (val) { uint64_t x = tt & VPm(m, i); return x | (x >> sh); }
    uint64_t x = tt & NVm(m, i);
    return x | (x << sh);
}
inline bool depends(uint64_t tt, int m, int i) { return cofactor(tt, m, i, 0) != cofactor(tt, m, i, 1); }
inline int support_list(uint64_t tt, int m, int* out) {
    int n = 0;
    for (int i = 0; i < m; i++) if (depends(tt, m, i)) out[n++] = i;
    return n;
}

struct Cube { uint8_t p, n; };
struct IsopRes { std::vector<Cube> cubes; uint64_t cover; };

struct TtCache {
    std::vector<IsopRes> store;
    struct Key { uint64_t L, U; int m; bool operator==(const Key& o) const { return L == o.L && U == o.U && m == o.m; } };
    struct KeyHash { size_t operator()(const Key& k) const { return (size_t)((k.L * 0x9E3779B97F4A7C15ull) ^ ((k.U + (uint64_t)k.m) * 0xC2B2AE3D27D4EB4Full)); } };
    std::unordered_map<Key, int, KeyHash> idx;
    TtCache() { reset(); }
    void reset() {
        store.clear(); idx.clear();
        store.push_back({{}, 0});                 // index 0: empty cover
        store.push_back({{Cube{0, 0}}, ~0ull});   // index 1: tautology (cover masked per m by callers)
    }
};
inline TtCache& tt_cache() { thread_local TtCache c; return c; }

inline int isop_rec(uint64_t L, uint64_t U, int m) {
    uint64_t full = FULLm(m);
    if (L == 0) return 0;
    if (U == full) return 1;
    TtCache& C = tt_cache();
    TtCache::Key key{L, U, m};
    auto it = C.idx.find(key);
    if (it != C.idx.end()) return it->second;
    int i = -1;
    for (int j = m - 1; j >= 0; j--)
        if (cofactor(L, m, j, 0) != cofactor(L, m, j, 1) || cofactor(U, m, j, 0) != cofactor(U, m, j, 1)) { i = j; break; }
    uint64_t L0 = cofactor(L, m, i, 0), L1 = cofactor(L, m, i, 1), U0 = cofactor(U, m, i, 0), U1 = cofactor(U, m, i, 1);
    int c0 = isop_rec(L0 & ~U1 & full, U0, m); uint64_t f0 = (c0 == 1 ? full : C.store[c0].cover);
    int c1 = isop_rec(L1 & ~U0 & full, U1, m); uint64_t f1 = (c1 == 1 ? full : C.store[c1].cover);
    uint64_t rem = ((L0 & ~f0) | (L1 & ~f1)) & full;
    int c2 = isop_rec(rem, U0 & U1, m); uint64_t f2 = (c2 == 1 ? full : C.store[c2].cover);
    IsopRes r;
    for (const Cube& cu : C.store[c0].cubes) r.cubes.push_back({cu.p, (uint8_t)(cu.n | (1u << i))});
    for (const Cube& cu : C.store[c1].cubes) r.cubes.push_back({(uint8_t)(cu.p | (1u << i)), cu.n});
    for (const Cube& cu : C.store[c2].cubes) r.cubes.push_back(cu);
    uint64_t vp = VPm(m, i);
    r.cover = ((f0 & ~vp) | (f1 & vp) | f2) & full;
    C.store.push_back(std::move(r));
    int id = (int)C.store.size() - 1;
    C.idx[key] = id;
    return id;
}
// top-level ISOP: returns the cubes (copied out so later cache resets cannot invalidate them)
inline std::vector<Cube> isop_cubes(uint64_t L, uint64_t U, int m) {
    TtCache& C = tt_cache();
    if (C.store.size() > 600000) C.reset();
    int id = isop_rec(L, U, m);
    return C.store[id].cubes;
}

// ---------------------------------------------------------------- recipe trees
enum : uint8_t { T_LEAF, T_CONST, T_AND, T_OR, T_XOR, T_MUX, T_ANDM, T_ORM };
struct TNode { uint8_t k; int a = 0, b = 0, i = 0, pol = 0; std::vector<int> kids; };
struct TreeArena {
    std::vector<TNode> T;
    std::unordered_map<std::string, int> fmemo;
    std::unordered_map<std::string, int> smemo;
    void reset() { T.clear(); fmemo.clear(); smemo.clear(); }
    int add(TNode n) { T.push_back(std::move(n)); return (int)T.size() - 1; }
    int leaf(int i, int pol) { TNode n; n.k = T_LEAF; n.i = i; n.pol = pol; return add(std::move(n)); }
    int cst(int v) { TNode n; n.k = T_CONST; n.i = v; return add(std::move(n)); }
    int bin(uint8_t k, int a, int b) { TNode n; n.k = k; n.a = a; n.b = b; return add(std::move(n)); }
};
inline TreeArena& arena() { thread_local TreeArena a; return a; }

inline int factor_tree(const std::vector<Cube>& cubes, int m) {
    TreeArena& A = arena();
    if (cubes.empty()) return A.cst(0);
    for (const Cube& c : cubes) if (c.p == 0 && c.n == 0) return A.cst(1);
    std::string key; key.reserve(cubes.size() * 2 + 1); key.push_back((char)m);
    for (const Cube& c : cubes) { key.push_back((char)c.p); key.push_back((char)c.n); }
    auto it = A.fmemo.find(key);
    if (it != A.fmemo.end()) return it->second;
    int res;
    if (cubes.size() == 1) {
        std::vector<int> lits;
        for (int i = 0; i < m; i++) if ((cubes[0].p >> i) & 1) lits.push_back(A.leaf(i, 0));
        for (int i = 0; i < m; i++) if ((cubes[0].n >> i) & 1) lits.push_back(A.leaf(i, 1));
        if (lits.size() == 1) res = lits[0];
        else { TNode n; n.k = T_ANDM; n.kids = lits; res = A.add(std::move(n)); }
    } else {
        int cnt[6][2] = {{0}};
        for (const Cube& c : cubes)
            for (int i = 0; i < m; i++) { if ((c.p >> i) & 1) cnt[i][0]++; if ((c.n >> i) & 1) cnt[i][1]++; }
        int bi = 0, bp = 0, bc = 0; bool have = false;
        for (int i = 0; i < m; i++)
            for (int pol = 0; pol < 2; pol++) {
                int c = cnt[i][pol];
                if (c == 0) continue;
                // max over (count, -i, pol)
                if (!have || c > bc || (c == bc && (i < bi || (i == bi && pol > bp)))) { bi = i; bp = pol; bc = c; have = true; }
            }
        if (!have || bc < 2) {
            std::vector<int> kids;
            for (const Cube& c : cubes) kids.push_back(factor_tree(std::vector<Cube>{c}, m));
            TNode n; n.k = T_ORM; n.kids = kids; res = A.add(std::move(n));
        } else {
            uint8_t bit = (uint8_t)(1u << bi);
            std::vector<Cube> with_l, without;
            for (const Cube& c : cubes) {
                if (bp == 0 && (c.p & bit)) with_l.push_back({(uint8_t)(c.p & ~bit), c.n});
                else if (bp == 1 && (c.n & bit)) with_l.push_back({c.p, (uint8_t)(c.n & ~bit)});
                else without.push_back(c);
            }
            int lf = A.leaf(bi, bp);
            int t1 = factor_tree(with_l, m);
            int andn = A.bin(T_AND, lf, t1);
            int t2 = factor_tree(without, m);
            res = A.bin(T_OR, andn, t2);
        }
    }
    A.fmemo[key] = res;
    return res;
}

inline int shannon_tree(uint64_t tt, int m, int top) {
    TreeArena& A = arena();
    uint64_t full = FULLm(m);
    if (tt == 0) return A.cst(0);
    if (tt == full) return A.cst(1);
    std::string key((const char*)&tt, 8); key.push_back((char)m); key.push_back((char)(top + 1));
    auto it = A.smemo.find(key);
    if (it != A.smemo.end()) return it->second;
    int sup[6]; int ns = support_list(tt, m, sup);
    int i = sup[0];
    for (int s = 0; s < ns; s++) if (sup[s] == top) { i = top; break; }
    uint64_t f0 = cofactor(tt, m, i, 0), f1 = cofactor(tt, m, i, 1);
    int res;
    if (f1 == (f0 ^ full)) { int x = A.leaf(i, 0); int r = shannon_tree(f0, m, -1); res = A.bin(T_XOR, x, r); }
    else if (f0 == 0) { int x = A.leaf(i, 0); int r = shannon_tree(f1, m, -1); res = A.bin(T_AND, x, r); }
    else if (f1 == 0) { int x = A.leaf(i, 1); int r = shannon_tree(f0, m, -1); res = A.bin(T_AND, x, r); }
    else if (f0 == full) { int x = A.leaf(i, 1); int r = shannon_tree(f1, m, -1); res = A.bin(T_OR, x, r); }
    else if (f1 == full) { int x = A.leaf(i, 0); int r = shannon_tree(f0, m, -1); res = A.bin(T_OR, x, r); }
    else { int a = shannon_tree(f1, m, -1); int b = shannon_tree(f0, m, -1); TNode n; n.k = T_MUX; n.i = i; n.a = a; n.b = b; res = A.add(std::move(n)); }
    A.smemo[key] = res;
    return res;
}

inline int eval_tree(Aig& g, int t, const int* leaves) {
    const TreeArena& A = arena();
    const TNode& n = A.T[t];
    switch (n.k) {
        case T_LEAF: return leaves[n.i] ^ n.pol;
        case T_CONST: return n.i ? 1 : 0;
        case T_AND: { int x = eval_tree(g, n.a, leaves); int y = eval_tree(g, n.b, leaves); return g.AND(x, y); }
        case T_OR: { int x = eval_tree(g, n.a, leaves); int y = eval_tree(g, n.b, leaves); return g.OR(x, y); }
        case T_XOR: { int x = eval_tree(g, n.a, leaves); int y = eval_tree(g, n.b, leaves); return g.XOR(x, y); }
        case T_MUX: { int a = eval_tree(g, n.a, leaves); int b = eval_tree(g, n.b, leaves); return g.MUX(leaves[n.i], a, b); }
        case T_ANDM: { std::vector<int> v; for (int k : n.kids) v.push_back(eval_tree(g, k, leaves)); return g.AND_many(v); }
        default: { std::vector<int> v; for (int k : n.kids) v.push_back(eval_tree(g, k, leaves)); return g.OR_many(v); }
    }
}

}  // namespace evo
