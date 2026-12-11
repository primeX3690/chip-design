// aig.hpp -- And-Inverter Graph for the EvoHDL native kernel.
// Literal encoding identical to evohdl/eda/aig.py: lit = 2*var + complement, var 0 = constant FALSE.
// Canonical layout used everywhere in the kernel: var 0, then ni inputs, then nl latch outputs, then AND nodes.
#pragma once
#include <algorithm>
#include <cstdint>
#include <cstring>
#include <vector>

namespace evo {

enum : uint8_t { K_C = 0, K_I = 1, K_L = 2, K_A = 3 };

// ---------------------------------------------------------------------------------------------------------------------
// Packed layout (v9): every node is exactly TWO 32-bit words, f0[v] and f1[v] (8 bytes). The node kind is folded into them:
//   var 0            : constant FALSE       (f0 = 0, f1 = 0)
//   input            : f0 = 0, f1 = 0       (var >= 1)
//   latch output     : f0 = 0, f1 = 1
//   AND              : f0 >= 2 (the smaller fanin literal), f1 >= f0
// Reading f0/f1 of a non-AND node still yields the constant variable (as before), so unguarded `lit >> 1` reads stay in range.
// Structural hashing is an open-addressing (linear probing) table of 32-bit node ids at <= 80% load, grown by x1.5 and
// addressed by multiply-shift (no power-of-two requirement): 4 B * (1.25..1.9 slots/node) = 5..7.6 B/node, so a node costs
// 8 + <= 7.6 = <= 15.6 bytes in total (see mem_bytes()). No per-node chain pointer, no kind byte.
// Rollback is O(1) per removed node: nodes are removed in LIFO order, which exactly undoes their insertions in a linear-
// probing table (a rehash reinserts in index order, which preserves that property).
// Determinism: the table never iterates by address or by hash order; ids are node indices, hash is a fixed integer mix.
// ---------------------------------------------------------------------------------------------------------------------
struct Aig {
    std::vector<int32_t> f0{0}, f1{0};
    std::vector<int32_t> tab;                 // strash slots: node id or -1
    uint32_t tcount = 0;                      // AND count, retained when the hash index is released
    int ni = 0, nl = 0;
    std::vector<int32_t> latch_init;          // per latch
    std::vector<int32_t> outs;                // output literals
    std::vector<int32_t> nexts;               // latch next-state literals (-1 = none)

    Aig() { tab.assign(1021, -1); }

    int size() const { return (int)f0.size(); }
    inline uint8_t kd(int v) const { return v == 0 ? K_C : f0[v] != 0 ? K_A : (f1[v] == 0 ? K_I : K_L); }
    inline bool is_and(int v) const { return f0[v] != 0; }
    static inline uint32_t hsh(int32_t a, int32_t b) {
        uint64_t x = (uint64_t)(uint32_t)a * 0x9E3779B97F4A7C15ull ^ ((uint64_t)(uint32_t)b + 0x7F4A7C15ull) * 0xC2B2AE3D27D4EB4Full;
        x ^= x >> 29; x *= 0xBF58476D1CE4E5B9ull; x ^= x >> 32;
        return (uint32_t)x;
    }
    inline uint32_t slot_of(uint32_t h) const { return (uint32_t)(((uint64_t)h * (uint64_t)tab.size()) >> 32); }
    inline uint32_t next_slot(uint32_t s) const { return s + 1 == (uint32_t)tab.size() ? 0 : s + 1; }
    void reserve(size_t n) { f0.reserve(n); f1.reserve(n); }
    size_t node_bytes() const { return (f0.capacity() + f1.capacity()) * sizeof(int32_t); }
    // bytes really held by this graph's node storage + strash table (capacity based, honest)
    size_t mem_bytes() const { return node_bytes() + tab.capacity() * sizeof(int32_t); }
    double bytes_per_node() const { return size() ? (double)mem_bytes() / size() : 0.0; }
    // Release slack in the node vectors and, when present, shrink the strash table to ~70% load.
    void compact() {
        f0.shrink_to_fit(); f1.shrink_to_fit();
        size_t want = std::max<size_t>(1021, (size_t)tcount * 10 / 7 + 1);
        if (want < tab.size()) { rehash(want); tab.shrink_to_fit(); }
    }
    void release_strash() { std::vector<int32_t>().swap(tab); }
    void ensure_strash() {
        if (tab.empty()) rehash(std::max<size_t>(1021, (size_t)tcount * 10 / 7 + 1));
    }

    int new_input() { f0.push_back(0); f1.push_back(0); ni++; return ((int)f0.size() - 1) << 1; }
    int new_latch(int32_t init) { f0.push_back(0); f1.push_back(1); nl++; latch_init.push_back(init); nexts.push_back(-1); return ((int)f0.size() - 1) << 1; }

    void table_insert(int v) {
        uint32_t s = slot_of(hsh(f0[v], f1[v]));
        while (tab[s] >= 0) s = next_slot(s);
        tab[s] = v;
    }
    void rehash(size_t cap) {
        tab.assign(cap, -1);
        for (int v = 1; v < size(); v++) if (f0[v] != 0) table_insert(v);   // index order: keeps LIFO-undo exact
    }
    void table_remove(int v) {
        uint32_t s = slot_of(hsh(f0[v], f1[v]));
        while (tab[s] != v) s = next_slot(s);
        tab[s] = -1;
    }

    int AND(int a, int b) {
        if (a > b) std::swap(a, b);
        if (a == 0) return 0;
        if (a == 1) return b;
        if (a == b) return a;
        if (a == (b ^ 1)) return 0;
        for (int pass = 0; pass < 2; pass++) {
            int x = pass ? b : a, y = pass ? a : b;
            int vx = x >> 1;
            if (f0[vx] != 0) {
                int p = f0[vx], q = f1[vx];
                if (!(x & 1)) {
                    if (y == p || y == q) return x;
                    if (y == (p ^ 1) || y == (q ^ 1)) return 0;
                } else {
                    if (y == (p ^ 1) || y == (q ^ 1)) return y;
                }
            }
        }
        ensure_strash();
        uint32_t s = slot_of(hsh(a, b));
        for (int v = tab[s]; v >= 0; v = tab[s]) {
            if (f0[v] == a && f1[v] == b) return v * 2;
            s = next_slot(s);
        }
        if ((size_t)(tcount + 1) * 5 > tab.size() * 4) { rehash(tab.size() * 3 / 2 + 1); s = slot_of(hsh(a, b)); while (tab[s] >= 0) s = next_slot(s); }
        f0.push_back(a); f1.push_back(b);
        int v = (int)f0.size() - 1;
        tab[s] = v; tcount++;
        return v * 2;
    }
    int OR(int a, int b) { return AND(a ^ 1, b ^ 1) ^ 1; }
    int XOR(int a, int b) { int t = AND(a, b) ^ 1; int u = OR(a, b); return AND(t, u); }
    int MUX(int s, int t, int e) {
        if (t == e) return t;
        int x = AND(s, t); int y = AND(s ^ 1, e);
        return OR(x, y);
    }
    int AND_many(std::vector<int> l) {
        if (l.empty()) return 1;
        while (l.size() > 1) {
            std::vector<int> nx;
            for (size_t i = 0; i + 1 < l.size(); i += 2) nx.push_back(AND(l[i], l[i + 1]));
            if (l.size() % 2) nx.push_back(l.back());
            l.swap(nx);
        }
        return l[0];
    }
    int OR_many(const std::vector<int>& l) {
        if (l.empty()) return 0;
        std::vector<int> c(l.size());
        for (size_t i = 0; i < l.size(); i++) c[i] = l[i] ^ 1;
        return AND_many(c) ^ 1;
    }
    int checkpoint() const { return size(); }
    void rollback(int mark) {
        if (mark < size()) ensure_strash();
        for (int v = size() - 1; v >= mark; v--) {
            if (f0[v] != 0) { table_remove(v); tcount--; }
            else if (f1[v] == 0) ni--; else { nl--; latch_init.pop_back(); nexts.pop_back(); }
        }
        f0.resize(mark); f1.resize(mark);
    }
    // all roots: outputs and latch next-state literals
    void roots(std::vector<int>& r) const {
        r = outs;
        for (int x : nexts) if (x >= 0) r.push_back(x);
    }
    int num_ands_all() const { int c = 0; for (int v = 1; v < size(); v++) c += f0[v] != 0; return c; }
    std::vector<int> levels() const {
        std::vector<int> lv(size(), 0);
        for (int v = 1; v < size(); v++)
            if (f0[v] != 0) lv[v] = 1 + std::max(lv[f0[v] >> 1], lv[f1[v] >> 1]);
        return lv;
    }
    int depth() const {
        auto lv = levels(); std::vector<int> r; roots(r);
        int d = 0; for (int l : r) d = std::max(d, lv[l >> 1]);
        return d;
    }
    // copy interface (inputs, latches) of `o` into this empty Aig; returns var map (old var -> new lit)
    void copy_interface(const Aig& o, std::vector<int>& m) {
        m.assign(o.size(), 0);
        for (int i = 0; i < o.ni; i++) m[1 + i] = new_input();
        for (int j = 0; j < o.nl; j++) m[1 + o.ni + j] = new_latch(o.latch_init[j]);
    }
    void finish_map(const Aig& o, const std::vector<int>& m) {
        for (int l : o.outs) outs.push_back(m[l >> 1] ^ (l & 1));
        for (int j = 0; j < o.nl; j++) nexts[j] = o.nexts[j] >= 0 ? (m[o.nexts[j] >> 1] ^ (o.nexts[j] & 1)) : -1;
    }
    // Aig.cleanup(): keep only logic reachable from the roots (inputs and latches kept), re-hashing every AND.
    Aig cleanup() const {
        Aig n; std::vector<int> m;
        n.copy_interface(*this, m);
        std::vector<uint8_t> reach(size(), 0);
        std::vector<int> st, r; roots(r);
        for (int l : r) st.push_back(l >> 1);
        while (!st.empty()) {
            int v = st.back(); st.pop_back();
            if (v == 0 || reach[v]) continue;
            reach[v] = 1;
            if (f0[v] != 0) { st.push_back(f0[v] >> 1); st.push_back(f1[v] >> 1); }
        }
        for (int v = 1; v < size(); v++)
            if (reach[v] && f0[v] != 0) {
                int a = f0[v], b = f1[v];
                m[v] = n.AND(m[a >> 1] ^ (a & 1), m[b >> 1] ^ (b & 1));
            }
        n.finish_map(*this, m);
        return n;
    }
};

}  // namespace evo
