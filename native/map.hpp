// map.hpp -- cut-based technology mapper (port of evohdl/eda/techmap.py, mapper v2, no choice classes).
// Priority cuts (K<=6) -> Boolean matching through an NPN-orbit table -> area-flow / arrival DP -> flow rounds with real
// reference counts -> exact-area recovery.  Library data (areas, nominal delays, cell function groups) is supplied by Python.
#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <unordered_map>
#include <vector>
#include <initializer_list>
#include <memory>
#include "aig.hpp"
#include "opt.hpp"
#include "power.hpp"
#include "simd.hpp"
#include "tt.hpp"

namespace evo {

static const double INF = std::numeric_limits<double>::infinity();

struct Match { int cell; uint8_t perm[6]; uint8_t neg[6]; size_t group; };
struct MKey { int n; uint64_t tt; bool operator==(const MKey& o) const { return n == o.n && tt == o.tt; } };
struct MKeyHash { size_t operator()(const MKey& k) const { return (size_t)((k.tt * 0x9E3779B97F4A7C15ull) ^ ((uint64_t)k.n * 0xC2B2AE3D27D4EB4Full)); } };

struct MapGroup { int n; uint64_t f; std::vector<int> picks; };

struct MapLib {
    std::vector<double> area, delay;
    int inv = -1;
    int k = 6;
    std::vector<MapGroup> groups;
    std::unordered_map<MKey, std::vector<Match>, MKeyHash> table;
    struct PinTransform { std::array<uint8_t, 6> perm, neg; };
    std::vector<std::vector<PinTransform>> pin_symmetries;
    bool has2 = false;
    bool power_priority = false;
    // v12: NPN-signature bitset over every key of `table` (exact pre-filter: a signature miss proves there is no library match)
    static const int SIGBITS = 22;
    std::vector<uint64_t> sigbits;
    inline bool sig_maybe(uint32_t sig) const { uint32_t b = sig & ((1u << SIGBITS) - 1); return (sigbits[b >> 6] >> (b & 63)) & 1; }
    // v12: power data per map-lib cell (6 pin capacitances in pF, leakage in uW); empty = power-unaware library
    std::vector<double> pcap6, leak_uw;
    double inv_leak() const { return (inv >= 0 && (size_t)inv < leak_uw.size()) ? leak_uw[inv] : 0.0; }
    double inv_cap() const { return (inv >= 0 && (size_t)(inv * 6) < pcap6.size()) ? pcap6[(size_t)inv * 6] : 0.0; }

    // orbit of f under input permutation + negation (same BFS and generator order as techmap.npn_orbit)
    static void orbit(uint64_t f, int n, std::vector<std::pair<uint64_t, std::pair<std::array<uint8_t, 6>, std::array<uint8_t, 6>>>>& out) {
        uint64_t full = FULLm(n);
        std::array<uint8_t, 6> ident{}, zero{};
        for (int i = 0; i < n; i++) ident[i] = (uint8_t)i;
        std::unordered_map<uint64_t, size_t> seen;
        out.clear();
        seen[f] = 0; out.push_back({f, {ident, zero}});
        uint64_t M1[6], M0[6], A[6], B[6], keep[6]; int s[6];
        for (int i = 0; i < n; i++) { M1[i] = VPm(n, i); M0[i] = NVm(n, i); s[i] = 1 << i; }
        for (int i = 0; i + 1 < n; i++) { A[i] = VPm(n, i) & NVm(n, i + 1); B[i] = NVm(n, i) & VPm(n, i + 1); keep[i] = full ^ A[i] ^ B[i]; }
        std::vector<size_t> frontier{0}, nxt;
        while (!frontier.empty()) {
            nxt.clear();
            for (size_t fi : frontier) {
                uint64_t tt = out[fi].first;
                auto perm = out[fi].second.first; auto neg = out[fi].second.second;
                for (int i = 0; i < n; i++) {
                    uint64_t t2 = ((tt & M1[i]) >> s[i]) | ((tt & M0[i]) << s[i]);
                    if (!seen.count(t2)) {
                        int j = 0; while (perm[j] != i) j++;
                        auto nn = neg; nn[j] ^= 1;
                        seen[t2] = out.size(); out.push_back({t2, {perm, nn}}); nxt.push_back(out.size() - 1);
                    }
                }
                for (int i = 0; i + 1 < n; i++) {
                    uint64_t t2 = (tt & keep[i]) | ((tt & A[i]) << s[i]) | ((tt & B[i]) >> s[i]);
                    if (!seen.count(t2)) {
                        auto pp = perm;
                        for (int x = 0; x < n; x++) pp[x] = (perm[x] == i) ? (uint8_t)(i + 1) : (perm[x] == i + 1) ? (uint8_t)i : perm[x];
                        seen[t2] = out.size(); out.push_back({t2, {pp, neg}}); nxt.push_back(out.size() - 1);
                    }
                }
            }
            frontier.swap(nxt);
        }
    }
    void build() {
        table.clear(); has2 = false;
        pin_symmetries.assign(groups.size(), {});
        sigbits.assign((size_t)1 << (SIGBITS - 6), 0);
        std::vector<std::pair<uint64_t, std::pair<std::array<uint8_t, 6>, std::array<uint8_t, 6>>>> orb;
        for (size_t gi = 0; gi < groups.size(); gi++) {
            const MapGroup& g = groups[gi];
            PinTransform t{};
            std::iota(t.perm.begin(), t.perm.end(), 0);
            // Enumerate equivalent pin assignments for small cells once per function.
            // For wide cells also check individual pin swaps, with a fixed search bound.
            auto symmetry = [&]() {
                for (int word = 0; word < (1 << g.n); word++) {
                    int src = 0;
                    for (int pin = 0; pin < g.n; pin++)
                        src |= (((word >> t.perm[pin]) & 1) ^ t.neg[pin]) << pin;
                    if (((g.f >> src) ^ (g.f >> word)) & 1) return false;
                }
                return true;
            };
            auto& transforms = pin_symmetries[gi];
            if (g.n <= 3) {
                static constexpr uint8_t permutations[][3] = {
                    {0, 1, 2}, {0, 2, 1}, {1, 0, 2}, {1, 2, 0}, {2, 0, 1}, {2, 1, 0}
                };
                for (const auto& pins : permutations) {
                    if (g.n == 2 && pins[2] != 2) continue;
                    std::copy(pins, pins + 3, t.perm.begin());
                    for (int mask = 0; mask < (1 << g.n); mask++) {
                        for (int pin = 0; pin < g.n; pin++) t.neg[pin] = (mask >> pin) & 1;
                        if (symmetry()) transforms.push_back(t);
                    }
                }
            } else {
                transforms.push_back(t);
                for (int i = 0; i < g.n; i++) for (int j = i + 1; j < g.n; j++) {
                    std::swap(t.perm[i], t.perm[j]);
                    if (symmetry()) transforms.push_back(t);
                    std::swap(t.perm[i], t.perm[j]);
                }
            }
            orbit(g.f, g.n, orb);
            if (g.n == 2) has2 = true;
            for (auto& e : orb) {
                auto& lst = table[MKey{g.n, e.first}];
                for (int c : g.picks) {
                    Match m; m.cell = c; m.group = gi;
                    for (int i = 0; i < 6; i++) { m.perm[i] = e.second.first[i]; m.neg[i] = e.second.second[i]; }
                    lst.push_back(m);
                }
                uint32_t b = simd::npn_sig_ref(e.first, g.n) & ((1u << SIGBITS) - 1); sigbits[b >> 6] |= 1ull << (b & 63);
            }
        }
    }
};

enum : int8_t { C_LEAF = 0, C_INV = 1, C_WIRE = 2, C_CONST = 3, C_CELL = 4 };
struct Cand { int8_t kind = C_LEAF; int8_t nf = 0; int16_t cell = 0; int fin[6] = {0, 0, 0, 0, 0, 0}; };   // 28 bytes (v12; was 32): library < 32768 cells


// v12 memory: chunked pools instead of vector-of-vectors / one big growing vector.  Index addressing is unchanged, elements never move (no
// reallocation spikes: a std::vector doubling its cut pool used to cost 3x the final size at its peak) and a per-key list costs 6 bytes instead of
// a 24-byte vector header plus malloc slack.  Results are bit-identical.
template <class T> struct ChunkPool {
    static const size_t SH = 16, CH = (size_t)1 << SH;
    std::vector<std::unique_ptr<T[]>> ch; size_t n = 0;
    size_t size() const { return n; }
    T& operator[](size_t i) { return ch[i >> SH][i & (CH - 1)]; }
    const T& operator[](size_t i) const { return ch[i >> SH][i & (CH - 1)]; }
    void push_back(const T& v) { if ((n >> SH) >= ch.size()) ch.emplace_back(new T[CH]); ch[n >> SH][n & (CH - 1)] = v; n++; }
    void clear() { ch.clear(); n = 0; }
};
template <class T> struct PoolStore {
    ChunkPool<T> pool; std::vector<uint32_t> start; std::vector<uint16_t> cnt;
    struct View {
        const ChunkPool<T>* p; uint32_t s, n;
        size_t size() const { return n; }
        bool empty() const { return n == 0; }
        const T& operator[](size_t i) const { return (*p)[s + i]; }
        const T& front() const { return (*p)[s]; }
        struct It { const ChunkPool<T>* p; uint32_t i; const T& operator*() const { return (*p)[i]; } It& operator++() { i++; return *this; } bool operator!=(const It& o) const { return i != o.i; } };
        It begin() const { return {p, s}; } It end() const { return {p, s + n}; }
    };
    void init(size_t keys) { start.assign(keys, 0); cnt.assign(keys, 0); }
    View operator[](size_t key) const { return {&pool, start[key], cnt[key]}; }
    void set(size_t key, const T* d, size_t m) { start[key] = (uint32_t)pool.size(); cnt[key] = (uint16_t)m; for (size_t i = 0; i < m; i++) pool.push_back(d[i]); }
    void set(size_t key, const std::vector<T>& v) { set(key, v.data(), v.size()); }
    void set(size_t key, std::initializer_list<T> v) { set(key, v.begin(), v.size()); }
};

struct MapResult {
    int status = 0;                    // 0 ok, 1 no library match for some node
    int bad_node = 0;
    double dmin = 0, dreq = 0;         // delay-objective mapping: fastest achievable nominal delay and the delay the area recovery was allowed
    std::vector<Cand> choice;          // index 2*v+ph
};

inline uint64_t expand_tt(uint64_t tt, const Cut& fr, const Cut& to) {
    bool same = fr.n == to.n;
    if (same) for (int i = 0; i < fr.n; i++) if (fr.v[i] != to.v[i]) { same = false; break; }
    if (same) return tt;
    bool present[6] = {false, false, false, false, false, false};
    for (int i = 0; i < fr.n; i++) { int p = 0; while (to.v[p] != fr.v[i]) p++; present[p] = true; }
    uint64_t cur = tt; int curm = fr.n;
    for (int j = 0; j < to.n; j++) {
        if (present[j]) continue;
        int s = 1 << j; uint64_t chunk = (s >= 64) ? ~0ull : ((1ull << s) - 1);
        uint64_t res = 0;
        for (int c = 0; c < (1 << curm) / s; c++) {
            uint64_t piece = (cur >> (c * s)) & chunk;
            res |= (piece | (piece << s)) << (c * 2 * s);
        }
        cur = res; curm++;
    }
    return cur;
}

struct CutEnt { Cut c; uint64_t tt; };


// ---------------------------------------------------------------------------------------------------------------------------------
// Choice classes (structural choices): rep var -> alternative structures (member var, phase) with function(member) = function(rep)^phase.
// Exact port of TechMapper._validate_members / _class_order (same DFS order, same cycle breaking) so that the native class-aware mapper is
// bit-identical to the Python reference.
struct ChoiceMembers { std::vector<int> start, mem, ph; std::vector<uint8_t> alive; };

inline ChoiceMembers choice_csr(int N, const int* rep, const int* mem, const int* ph, int n) {
    ChoiceMembers c; c.start.assign(N + 1, 0);
    for (int i = 0; i < n; i++) c.start[rep[i] + 1]++;
    for (int v = 0; v < N; v++) c.start[v + 1] += c.start[v];
    c.mem.assign(n, 0); c.ph.assign(n, 0); c.alive.assign(n, 1);
    std::vector<int> pos(c.start.begin(), c.start.end() - 1);
    for (int i = 0; i < n; i++) { int k = pos[rep[i]]++; c.mem[k] = mem[i]; c.ph[k] = ph[i]; }      // stable: insertion order per rep
    return c;
}

// returns 0 ok, 1 = combinational cycle in the representative network
inline int choice_prepare(const Aig& g, ChoiceMembers& cm, std::vector<int>& order, std::vector<uint8_t>& is_member) {
    const int N = g.size();
    std::vector<uint8_t> referenced(N, 0);
    for (int v = 1; v < N; v++) if (g.is_and(v)) { referenced[g.f0[v] >> 1] = 1; referenced[g.f1[v] >> 1] = 1; }
    for (int r = 0; r < N; r++)
        for (int k = cm.start[r]; k < cm.start[r + 1]; k++)
            cm.alive[k] = (!referenced[cm.mem[k]] && g.kd(cm.mem[k]) == K_A && g.kd(r) == K_A) ? 1 : 0;
    std::vector<uint8_t> init_member(N, 0);
    for (int r = 0; r < N; r++) for (int k = cm.start[r]; k < cm.start[r + 1]; k++) if (cm.alive[k]) init_member[cm.mem[k]] = 1;
    std::vector<int> ands;
    for (int v = 1; v < N; v++) if (g.kd(v) == K_A && !init_member[v]) ands.push_back(v);
    auto nedges = [&](int r) { int c = 2; for (int k = cm.start[r]; k < cm.start[r + 1]; k++) if (cm.alive[k]) c += 2; return c; };
    // edge e of r: e<2 -> fanin e of r (no source member); else the (e-2)/2-th alive member's fanin (e-2)%2
    auto edge = [&](int r, int e, int& src) {
        if (e < 2) { src = -1; return (e ? g.f1[r] : g.f0[r]) >> 1; }
        int idx = (e - 2) / 2, side = (e - 2) % 2, seen = 0;
        for (int k = cm.start[r]; k < cm.start[r + 1]; k++) if (cm.alive[k]) { if (seen++ == idx) { src = k; int m = cm.mem[k]; return (side ? g.f1[m] : g.f0[m]) >> 1; } }
        src = -1; return 0;
    };
    for (int attempt = 0; attempt < 100000; attempt++) {
        std::vector<uint8_t> state(N, 0); order.clear();
        int cul_r = -1, cul_k = -1; bool bad_rep = false;
        struct Fr { int node, e, via; };                       // via: member slot through which the node was entered (-1: representative edge)
        std::vector<Fr> stack;
        for (int root : ands) {
            if (state[root]) continue;
            state[root] = 1; stack.push_back({root, 0, -1});
            while (!stack.empty() && cul_r < 0 && !bad_rep) {
                int r = stack.back().node, e = stack.back().e;
                if (e == nedges(r)) { state[r] = 2; order.push_back(r); stack.pop_back(); continue; }
                stack.back().e++;
                int src; int d = edge(r, e, src);
                if (g.kd(d) != K_A) continue;
                if (state[d] == 0) { state[d] = 1; stack.push_back({d, 0, src}); }
                else if (state[d] == 1) {
                    if (src >= 0) { cul_r = r; cul_k = src; }
                    else {                                       // representative edge closes a cycle through member edges: drop the latest one
                        int idx = (int)stack.size() - 1; while (idx >= 0 && stack[idx].node != d) idx--;
                        for (int j = (int)stack.size() - 1; j > idx; j--) if (stack[j].via >= 0) { cul_r = stack[j - 1].node; cul_k = stack[j].via; break; }
                        if (cul_r < 0) bad_rep = true;
                    }
                }
            }
            if (cul_r >= 0 || bad_rep) break;
        }
        if (bad_rep) return 1;
        if (cul_r < 0) {
            is_member.assign(N, 0);
            for (int r = 0; r < N; r++) for (int k = cm.start[r]; k < cm.start[r + 1]; k++) if (cm.alive[k]) is_member[cm.mem[k]] = 1;
            return 0;
        }
        cm.alive[cul_k] = 0;
    }
    return 1;
}

// delay_slack / delay_target (delay objective only): the exact-area recovery runs against required time
//   req_out = max(D_min * (1 + delay_slack), delay_target)  instead of D_min, i.e. it walks the (area, delay) Pareto frontier of the cover.
inline MapResult map_aig(const Aig& g, const MapLib& L, const double* area_in, bool delay_obj, int max_cuts, int recovery_passes, double delay_slack = 0.0, double delay_target = 0.0, const ChoiceMembers* ch = nullptr, int pareto_k = 0, const PowerCtx* pw = nullptr) {
    MapResult R;
    if (L.area.size() >= 32000) { R.status = 3; return R; }          // Cand::cell is 16 bit
    const int N = g.size();
    const int K = L.k;
    const double* area = area_in ? area_in : L.area.data();
    const double inv_a = area[L.inv], inv_d = L.delay[L.inv];
    // v12 power-aware cost: area + w_power * (cell leakage + sum over pins of 0.5*alpha(leaf)*(pin cap + wire)*Vdd^2*f); identical to the area DP when pw is off
    const bool pw_on = pw && pw->on() && L.pcap6.size() >= (size_t)6 * L.area.size() && L.leak_uw.size() >= L.area.size();
    const bool power_priority = L.power_priority && pw_on;
    const bool area_seed = power_priority && delay_obj && delay_target > 0 && pareto_k == 0;
    auto cell_cost = [&](int cell, const int* fin, int nf) -> double {
        double c = area[cell];
        if (pw_on) { double sw = 0.0; for (int j = 0; j < nf; j++) sw += (double)pw->alpha[fin[j] >> 1] * (L.pcap6[(size_t)cell * 6 + j] + pw->wire_cap); c += pw->w_power * (L.leak_uw[cell] + pw->k_dyn * sw); }
        return c;
    };
    auto inv_cost = [&](int v) -> double {
        if (!pw_on) return inv_a;
        return inv_a + pw->w_power * (L.inv_leak() + pw->k_dyn * (double)pw->alpha[v] * (L.inv_cap() + pw->wire_cap));
    };
    auto cand_area = [&](const Cand& c) -> double {
        switch (c.kind) { case C_INV: return inv_cost(c.fin[0] >> 1); case C_CELL: return cell_cost(c.cell, c.fin, c.nf); default: return 0.0; }
    };
    auto cand_delay = [&](const Cand& c) -> double {
        switch (c.kind) { case C_INV: return inv_d; case C_CELL: return L.delay[c.cell]; default: return 0.0; }
    };
    auto keylt = [&](double c1, double a1, double c2, double a2) {      // (c1,a1) < (c2,a2) for the objective
        if (!delay_obj || area_seed) return c1 < c2 || (c1 == c2 && a1 < a2);
        return a1 < a2 || (a1 == a2 && c1 < c2);
    };
    std::vector<int> order; std::vector<uint8_t> is_member(N, 0);
    ChoiceMembers cm; bool has_choice = ch && !ch->mem.empty();
    if (has_choice) {
        cm = *ch;
        if (choice_prepare(g, cm, order, is_member)) { R.status = 3; return R; }          // 3: combinational cycle in the representative network
    } else {
        for (int v = 1; v < N; v++) if (g.kd(v) == K_A) order.push_back(v);
    }
    std::vector<int> fan(N, 0);
    for (int v = 1; v < N; v++) if (g.kd(v) == K_A && !is_member[v]) { fan[g.f0[v] >> 1]++; fan[g.f1[v] >> 1]++; }
    std::vector<int> roots;
    { std::vector<int> r; g.roots(r); for (int l : r) if ((l >> 1) != 0) roots.push_back(l); }
    for (int l : roots) fan[l >> 1]++;

    PoolStore<Cand> cands; cands.init(2 * (size_t)N); std::vector<Cand> t0, t1;           // t0/t1: per-node build buffers, committed into the pool
    R.choice.assign(2 * (size_t)N, Cand());
    std::vector<int> choice_idx(2 * (size_t)N, -1);            // index into cands[key], -1 = inverter bridge / leaf
    std::vector<double> cost(2 * (size_t)N, 0.0), arr(2 * (size_t)N, 0.0);
    std::vector<double> est(N);
    for (int v = 0; v < N; v++) est[v] = std::max(1.0, (double)fan[v]);
    auto& choice = R.choice;

    auto mk_inv = [&](int v, int ph) { Cand c; c.kind = C_INV; c.nf = 1; c.fin[0] = v * 2 + (1 - ph); return c; };

    auto select = [&](int v) -> bool {
        struct B { bool ok = false; double c = 0, a = 0; Cand cd; int idx = -1; };
        B best[2];
        for (int ph = 0; ph < 2; ph++) {
            const auto& cl = cands[2 * (size_t)v + ph];
            for (size_t ii = 0; ii < cl.size(); ii++) {
                const Cand& cd = cl[ii];
                double c = cand_area(cd), a = 0.0;
                for (int i = 0; i < cd.nf; i++) {
                    int f = cd.fin[i];
                    c += cost[f] / est[f >> 1];
                    if (arr[f] > a) a = arr[f];
                }
                a += cand_delay(cd);
                if (!best[ph].ok || keylt(c, a, best[ph].c, best[ph].a)) { best[ph].ok = true; best[ph].c = c; best[ph].a = a; best[ph].cd = cd; best[ph].idx = (int)ii; }
            }
        }
        for (int ph = 0; ph < 2; ph++) {
            B& o = best[1 - ph];
            if (!o.ok) continue;
            double c = o.c + inv_cost(v), a = o.a + inv_d;
            if (!best[ph].ok || keylt(c, a, best[ph].c, best[ph].a)) {
                if (best[1 - ph].cd.kind != C_INV) {
                    best[ph].ok = true; best[ph].c = c; best[ph].a = a; best[ph].cd = mk_inv(v, ph); best[ph].idx = -1;
                }
            }
        }
        if (!best[0].ok || !best[1].ok) { R.status = 1; R.bad_node = v; return false; }
        for (int ph = 0; ph < 2; ph++) {
            size_t key = 2 * (size_t)v + ph;
            choice[key] = best[ph].cd; choice_idx[key] = best[ph].idx; cost[key] = best[ph].c; arr[key] = best[ph].a;
        }
        return true;
    };

    // ---- pass 1
    for (int v = 1; v < N; v++) {
        if (g.kd(v) != K_A) {
            Cand lf; lf.kind = C_LEAF;
            choice[2 * (size_t)v] = lf; cost[2 * (size_t)v] = 0.0; arr[2 * (size_t)v] = 0.0;
            choice[2 * (size_t)v + 1] = mk_inv(v, 1); cost[2 * (size_t)v + 1] = inv_cost(v); arr[2 * (size_t)v + 1] = inv_d;
        }
    }
    ChunkPool<CutEnt> pool2;
    std::vector<int> st2(N, 0), cc2(N, 0);
    auto leaf_ent = [&](int v) { CutEnt e; e.c.n = 1; e.c.v[0] = v; e.tt = 2; return e; };
    std::vector<Cut> merged_c;
    struct Src { Cut la, lb; uint64_t ta, tb; int ca, cb, sp; };
    std::vector<Src> merged_s;
    struct Scored { double score; int len; Cut cut; };
    std::vector<uint64_t> v_ctt, v_ea, v_eb, v_fq, v_rtt; std::vector<uint8_t> v_fl, v_rm; std::vector<uint32_t> v_rsig; std::vector<Cut> v_rleaves;   // per-node scratch (reused)
    for (int v = 1; v < N; v++) if (g.kd(v) != K_A) { st2[v] = (int)pool2.size(); pool2.push_back(leaf_ent(v)); cc2[v] = 1; }
    for (int v : order) {
        st2[v] = (int)pool2.size();
        merged_c.clear(); merged_s.clear();
        CutEnt zero; zero.c.n = 0; zero.tt = 0;
        const int nmem = has_choice ? (cm.start[v + 1] - cm.start[v]) : 0;
        for (int mi = -1; mi < nmem; mi++) {                    // the representative itself, then its alive members (same order as Python)
            int sv = v, sp = 0;
            if (mi >= 0) { int k = cm.start[v] + mi; if (!cm.alive[k]) continue; sv = cm.mem[k]; sp = cm.ph[k]; }
            int fa = g.f0[sv], fb = g.f1[sv];
            int a = fa >> 1, b = fb >> 1;
            int na = a ? cc2[a] : 1, nb = b ? cc2[b] : 1;
        for (int i = 0; i < na; i++) {
            const CutEnt& ea = a ? pool2[st2[a] + i] : zero;
            for (int j = 0; j < nb; j++) {
                const CutEnt& eb = b ? pool2[st2[b] + j] : zero;
                Cut u;
                if (!cut_union(ea.c, eb.c, K, u)) continue;
                bool hasv = false; for (int q = 0; q < u.n; q++) if (u.v[q] == v) hasv = true;
                if (hasv) continue;
                bool dup = false;
                for (const Cut& x : merged_c) if (cut_eq(x, u)) { dup = true; break; }
                if (dup) continue;
                merged_c.push_back(u);
                merged_s.push_back({ea.c, eb.c, ea.tt, eb.tt, fa & 1, fb & 1, sp});
            }
        }
        }
        std::vector<int> ord(merged_c.size());
        std::iota(ord.begin(), ord.end(), 0);
        std::sort(ord.begin(), ord.end(), [&](int x, int y) { return cut_less(merged_c[x], merged_c[y]); });
        std::vector<int> kept;
        for (int oi : ord) {
            bool dom = false;
            for (int ki : kept) if (cut_subset(merged_c[ki], merged_c[oi])) { dom = true; break; }
            if (!dom) kept.push_back(oi);
        }
        std::vector<uint64_t>& ctt = v_ctt; ctt.resize(kept.size());
        {   // v12: the polarity/AND/phase combination of all cut truth tables of this node, 4 cuts per instruction under AVX2
            v_ea.resize(kept.size() + 4); v_eb.resize(kept.size() + 4); v_fq.resize(kept.size() + 4); v_fl.resize(kept.size() + 4);
            for (size_t q = 0; q < kept.size(); q++) {
                const Cut& cut = merged_c[kept[q]]; const Src& s = merged_s[kept[q]];
                v_ea[q] = expand_tt(s.ta, s.la, cut); v_eb[q] = expand_tt(s.tb, s.lb, cut); v_fq[q] = FULLm(cut.n);
                v_fl[q] = (uint8_t)((s.ca ? 1 : 0) | (s.cb ? 2 : 0) | (s.sp ? 4 : 0));
            }
            simd::tt_and_pol(kept.size(), v_ea.data(), v_eb.data(), v_fq.data(), v_fl.data(), ctt.data());
        }
        // matching
        std::vector<Scored> scored;
        struct PerCut {
            std::vector<std::pair<int, Cand>> lst;
            double phase[2] = {INF, INF};
        };
        std::vector<PerCut> per(kept.size());
        v_rleaves.resize(kept.size()); v_rtt.resize(kept.size() + 4); v_rm.resize(kept.size() + 4); v_rsig.resize(kept.size() + 4);
        for (size_t q = 0; q < kept.size(); q++) {          // support reduction of every cut first (so the NPN signatures can be batched)
            const Cut& cut = merged_c[kept[q]];
            v_rm[q] = 0; v_rtt[q] = 0;
            if (cut.n == 0) continue;
            uint64_t tt = ctt[q];
            int keepv[6], nk = 0;
            for (int i = 0; i < cut.n; i++) if (depends(tt, cut.n, i)) keepv[nk++] = i;
            Cut leaves; uint64_t rtt = tt;
            if (nk == cut.n) leaves = cut;
            else {
                uint64_t out = 0;
                for (int qq = 0; qq < (1 << nk); qq++) {
                    int p = 0; for (int j = 0; j < nk; j++) if ((qq >> j) & 1) p |= 1 << keepv[j];
                    if ((tt >> p) & 1) out |= 1ull << qq;
                }
                rtt = out; leaves.n = (uint8_t)nk;
                for (int j = 0; j < nk; j++) leaves.v[j] = cut.v[keepv[j]];
            }
            v_rleaves[q] = leaves; v_rtt[q] = rtt; v_rm[q] = leaves.n;
        }
        simd::npn_sig_batch(kept.size(), v_rtt.data(), v_rm.data(), v_rsig.data());
        for (size_t q = 0; q < kept.size(); q++) {
            const Cut& cut = merged_c[kept[q]];
            if (cut.n == 0) continue;
            Cut leaves = v_rleaves[q]; uint64_t rtt = v_rtt[q];
            int m = leaves.n;
            for (int ph = 0; ph < 2; ph++) {
                double& best_score = per[q].phase[ph];
                uint64_t target = ph == 0 ? rtt : (rtt ^ FULLm(m));
                if (m == 0) {
                    Cand c; c.kind = C_CONST; c.cell = (int16_t)((target & 1) ? 1 : 0);
                    per[q].lst.push_back({ph, c}); best_score = std::min(best_score, 0.0); continue;
                }
                if (m == 1) {
                    int pol = (target == 2) ? 0 : 1;
                    Cand c; c.kind = C_WIRE; c.nf = 1; c.fin[0] = leaves.v[0] * 2 + pol;
                    per[q].lst.push_back({ph, c});
                    best_score = std::min(best_score, cost[(size_t)leaves.v[0] * 2 + pol] / est[leaves.v[0]]);
                    continue;
                }
                if (!L.sig_maybe(v_rsig[q])) continue;               // exact pre-filter: no key with this NPN signature exists in the library
                auto it = L.table.find(MKey{m, target});
                if (it == L.table.end()) continue;
                for (const Match& mt : it->second) {
                    Cand c; c.kind = C_CELL; c.cell = (int16_t)mt.cell; c.nf = (int8_t)m;
                    for (int j = 0; j < m; j++) c.fin[j] = leaves.v[mt.perm[j]] * 2 + mt.neg[j];
                    auto score = [&](const Cand& candidate) {
                        const double cell = cell_cost(candidate.cell, candidate.fin, m);
                        double total = L.power_priority ? cell : 0, latest = 0;
                        for (int j = 0; j < m; j++) {
                            int f = candidate.fin[j];
                            total += cost[f] / est[f >> 1];
                            latest = std::max(latest, arr[f]);
                        }
                        if (!L.power_priority) total += cell;
                        return total + (pw_on ? pw->cut_w_delay * latest : 0);
                    };
                    double cs = score(c);
                    if (power_priority) {
                        Cand original = c;
                        // Keep one binding per cell and cut. The cut/candidate pools remain bounded.
                        for (const auto& t : L.pin_symmetries[mt.group]) {
                            Cand bound = original;
                            for (int j = 0; j < m; j++) bound.fin[j] = original.fin[t.perm[j]] ^ t.neg[j];
                            double candidate_score = score(bound);
                            if (candidate_score < cs - 1e-12) { c = bound; cs = candidate_score; }
                        }
                    }
                    best_score = std::min(best_score, cs);
                    per[q].lst.push_back({ph, c});
                }
            }
            scored.push_back({std::min(per[q].phase[0], per[q].phase[1]), cut.n, cut});
            // remember which entry index: store q in len field high bits is messy; keep parallel map below
        }
        // scored.sort() by (score, len, cut)
        std::vector<int> sidx; {
            // rebuild index list aligned with `scored`
            for (size_t q = 0; q < kept.size(); q++) if (merged_c[kept[q]].n != 0) sidx.push_back((int)q);
        }
        std::vector<int> sord(scored.size());
        std::iota(sord.begin(), sord.end(), 0);
        std::sort(sord.begin(), sord.end(), [&](int x, int y) {
            if (scored[x].score != scored[y].score) return scored[x].score < scored[y].score;
            if (scored[x].len != scored[y].len) return scored[x].len < scored[y].len;
            return cut_less(scored[x].cut, scored[y].cut);
        });
        std::vector<int> top, extra;                         // indices into `kept`
        // Reserve each phase's cheapest direct cut before filling the shared budget.
        if (power_priority && max_cuts >= 2) {
            for (int ph = 0; ph < 2; ph++) {
                int best = -1;
                for (int si : sord) {
                    int q = sidx[si];
                    if (per[q].phase[ph] < (best < 0 ? INF : per[best].phase[ph])) best = q;
                }
                if (best >= 0 && (top.empty() || top.front() != best)) top.push_back(best);
            }
        }
        for (int si : sord) if (scored[si].score < INF && (int)top.size() < max_cuts &&
                                std::find(top.begin(), top.end(), sidx[si]) == top.end()) top.push_back(sidx[si]);
        for (int si : sord) if (scored[si].score == INF && (int)extra.size() < 3) extra.push_back(sidx[si]);
        t0.clear(); t1.clear(); auto& c0 = t0; auto& c1 = t1;
        auto same = [](const Cand& x, const Cand& y) {
            if (x.kind != y.kind || x.nf != y.nf || x.cell != y.cell) return false;
            for (int i = 0; i < x.nf; i++) if (x.fin[i] != y.fin[i]) return false;
            return true;
        };
        for (int q : top)
            for (auto& pr : per[q].lst) {
                auto& dst = pr.first == 0 ? c0 : c1;
                bool dup = false; for (const Cand& x : dst) if (same(x, pr.second)) { dup = true; break; }
                if (!dup) dst.push_back(pr.second);
            }
        cands.set(2 * (size_t)v, t0); cands.set(2 * (size_t)v + 1, t1);
        int base = (int)pool2.size();
        for (int q : top) { CutEnt e; e.c = merged_c[kept[q]]; e.tt = ctt[q]; pool2.push_back(e); }
        for (int q : extra) { CutEnt e; e.c = merged_c[kept[q]]; e.tt = ctt[q]; pool2.push_back(e); }
        pool2.push_back(leaf_ent(v));
        cc2[v] = (int)pool2.size() - base;
        if (!select(v)) return R;
    }
    pool2.clear();

    // ---- reference counting helpers (recursive; callers run on a big-stack thread)
    std::vector<int> refs(2 * (size_t)N, 0);
    std::function<double(int)> ref = [&](int key) -> double {
        int c = refs[key]++;
        if (c) return 0.0;
        const Cand& cd = choice[key];
        double a = cand_area(cd);
        for (int i = 0; i < cd.nf; i++) a += ref(cd.fin[i]);
        return a;
    };
    std::function<double(int)> deref = [&](int key) -> double {
        if (--refs[key]) return 0.0;
        const Cand& cd = choice[key];
        double a = cand_area(cd);
        for (int i = 0; i < cd.nf; i++) a += deref(cd.fin[i]);
        return a;
    };
    auto rebuild_refs = [&]() {
        std::fill(refs.begin(), refs.end(), 0);
        for (int l : roots) ref((l >> 1) * 2 + (l & 1));
    };

    for (int round = 0; round < 2; round++) {
        rebuild_refs();
        std::vector<double> tot(N, 0.0);
        for (int v = 1; v < N; v++) tot[v] = (double)(refs[2 * v] + refs[2 * v + 1]);
        for (int v = 0; v < N; v++) est[v] = std::max(1.0, tot[v]);
        for (int v : order) if (!select(v)) return R;
    }

    // ---- per-node Pareto-frontier DP (delay objective, pareto_k > 0) -----------------------------------------------------------
    // Forward: every (node, phase) keeps up to pareto_k non-dominated (area-flow, arrival) points; a point of a candidate is built from the
    // cheapest fanin points that meet a common arrival threshold t (all distinct fanin arrivals are tried as t), plus inverter bridges
    // from the other phase.  Backward: required times are pushed from the roots (D_req = max(D_min*(1+slack), target)); every demanded key
    // takes its cheapest point with arrival <= required time, which in turn demands its fanins at (required - cell delay).  Followed by
    // the usual exact-area recovery passes against the same D_req.
    double pareto_dmin = -1.0;
    if (delay_obj && pareto_k > 0) {
        struct PE { double c, a; int ci; };                            // ci >= 0: index into cands[key]; -1 inverter bridge; -2 leaf
        PoolStore<PE> PL; PL.init(2 * (size_t)N);
        for (int v = 1; v < N; v++) if (g.kd(v) != K_A) { PL.set(2 * (size_t)v, {PE{0.0, 0.0, -2}}); PL.set(2 * (size_t)v + 1, {PE{inv_cost(v), inv_d, -1}}); }
        auto prune = [&](std::vector<PE>& L) {
            std::stable_sort(L.begin(), L.end(), [](const PE& x, const PE& y) { return x.a < y.a || (x.a == y.a && (x.c < y.c || (x.c == y.c && x.ci < y.ci))); });
            std::vector<PE> o; double bc = INF;
            for (const PE& e : L) if (e.c < bc - 1e-12) { o.push_back(e); bc = e.c; }
            if ((int)o.size() > pareto_k) {                              // thin: keep fastest, cheapest and evenly spaced points in between
                std::vector<PE> t; int n = (int)o.size();
                for (int i = 0; i < pareto_k; i++) t.push_back(o[pareto_k == 1 ? 0 : (long)i * (n - 1) / (pareto_k - 1)]);
                t.erase(std::unique(t.begin(), t.end(), [](const PE& x, const PE& y) { return x.a == y.a && x.c == y.c && x.ci == y.ci; }), t.end());
                o.swap(t);
            }
            L.swap(o);
        };
        auto build = [&](int v) -> bool {
            std::vector<PE> Lp[2];
            for (int ph = 0; ph < 2; ph++) {
                const auto& cl = cands[2 * (size_t)v + ph];
                for (size_t ci = 0; ci < cl.size(); ci++) {
                    const Cand& cd = cl[ci]; double ar = cand_area(cd), dl = cand_delay(cd);
                    if (cd.nf == 0) { Lp[ph].push_back({ar, dl, (int)ci}); continue; }
                    double tmin = 0; bool okf = true;
                    for (int i = 0; i < cd.nf; i++) { const auto& pl = PL[cd.fin[i]]; if (pl.empty()) { okf = false; break; } tmin = std::max(tmin, pl.front().a); }
                    if (!okf) continue;
                    double ts[6 * 16]; int nts = 0;
                    for (int i = 0; i < cd.nf; i++) for (const PE& p : PL[cd.fin[i]]) if (p.a >= tmin - 1e-12 && nts < 6 * 16) ts[nts++] = p.a;
                    std::sort(ts, ts + nts); nts = (int)(std::unique(ts, ts + nts) - ts);
                    for (int q = 0; q < nts; q++) {
                        double c = ar, amax = 0;
                        for (int i = 0; i < cd.nf; i++) {
                            const auto& pl = PL[cd.fin[i]]; int j = 0;
                            for (int z = 0; z < (int)pl.size(); z++) if (pl[z].a <= ts[q] + 1e-12) j = z;
                            c += pl[j].c / est[cd.fin[i] >> 1]; amax = std::max(amax, pl[j].a);
                        }
                        Lp[ph].push_back({c, amax + dl, (int)ci});
                    }
                }
                prune(Lp[ph]);
            }
            for (int ph = 0; ph < 2; ph++) {
                std::vector<PE> L2 = Lp[ph];
                for (const PE& e : Lp[1 - ph]) L2.push_back({e.c + inv_cost(v), e.a + inv_d, -1});
                prune(L2);
                PL.set(2 * (size_t)v + ph, L2);
            }
            return !PL[2 * (size_t)v].empty() && !PL[2 * (size_t)v + 1].empty();
        };
        std::vector<uint8_t> need(2 * (size_t)N, 0);
        std::vector<double> reqk(2 * (size_t)N, INF);
        auto forward = [&]() -> bool { for (int v : order) if (!build(v)) { R.status = 1; R.bad_node = v; return false; } return true; };
        auto pick = [&](size_t key, double rq, bool allow_inv) -> int {         // cheapest point with arrival <= rq (list: arrival asc, cost desc)
            const auto& L = PL[key]; int best = -1;
            for (int i = 0; i < (int)L.size(); i++) { if (!allow_inv && L[i].ci == -1) continue; if (best < 0) best = i; if (L[i].a <= rq + 1e-12) best = i; }
            return best;
        };
        auto cover = [&](double req_out) {
            std::fill(need.begin(), need.end(), 0); std::fill(reqk.begin(), reqk.end(), INF);
            for (int l : roots) { size_t k = (size_t)(l >> 1) * 2 + (l & 1); if (g.kd(l >> 1) == K_A) { need[k] = 1; reqk[k] = std::min(reqk[k], req_out); } }
            for (int oi = (int)order.size() - 1; oi >= 0; oi--) {
                int v = order[oi]; size_t k0 = 2 * (size_t)v, k1 = k0 + 1;
                if (!need[k0] && !need[k1]) continue;
                int e0 = -1, e1 = -1; bool inv0 = false, inv1 = false;
                for (int it = 0; it < 4; it++) {
                    double r0 = reqk[k0], r1 = reqk[k1]; uint8_t n0 = need[k0], n1 = need[k1];
                    e0 = n0 ? pick(k0, r0, !inv1) : -1; inv0 = e0 >= 0 && PL[k0][e0].ci == -1;
                    if (inv0) { need[k1] = 1; reqk[k1] = std::min(reqk[k1], reqk[k0] - inv_d); }
                    e1 = need[k1] ? pick(k1, reqk[k1], !inv0) : -1; inv1 = e1 >= 0 && PL[k1][e1].ci == -1;
                    if (inv1) { need[k0] = 1; reqk[k0] = std::min(reqk[k0], reqk[k1] - inv_d); }
                    if (r0 == reqk[k0] && r1 == reqk[k1] && n0 == need[k0] && n1 == need[k1] && (it > 0 || !(inv0 || inv1))) break;
                    if (it == 0 && !(inv0 || inv1)) break;
                }
                int es[2] = {e0, e1};
                for (int ph = 0; ph < 2; ph++) {
                    size_t key = 2 * (size_t)v + ph; if (!need[key] || es[ph] < 0) continue;
                    const PE& pe = PL[key][es[ph]];
                    if (pe.ci == -1) { choice[key] = mk_inv(v, ph); choice_idx[key] = -1; reqk[2 * (size_t)v + (1 - ph)] = std::min(reqk[2 * (size_t)v + (1 - ph)], reqk[key] - inv_d); need[2 * (size_t)v + (1 - ph)] = 1; }
                    else {
                        const Cand& cd = cands[key][pe.ci]; choice[key] = cd; choice_idx[key] = pe.ci;
                        for (int i = 0; i < cd.nf; i++) { size_t f = cd.fin[i]; need[f] = 1; reqk[f] = std::min(reqk[f], reqk[key] - cand_delay(cd)); }
                    }
                }
            }
            // actual arrivals of the chosen cover (non-demanded keys keep their fastest arrival)
            for (int v : order) {
                for (int pass = 0; pass < 2; pass++) for (int ph = 0; ph < 2; ph++) {
                    size_t key = 2 * (size_t)v + ph; const Cand& cd = choice[key];
                    if (!need[key]) { if (pass == 0) arr[key] = PL[key].empty() ? arr[key] : PL[key].front().a; continue; }
                    if ((cd.kind == C_INV) != (pass == 1)) continue;
                    double a = 0; for (int i = 0; i < cd.nf; i++) a = std::max(a, arr[cd.fin[i]]);
                    arr[key] = a + cand_delay(cd);
                }
            }
        };
        if (!forward()) return R;
        pareto_dmin = 0.0;
        for (int l : roots) if (g.kd(l >> 1) == K_A) pareto_dmin = std::max(pareto_dmin, PL[(size_t)(l >> 1) * 2 + (l & 1)].front().a);
        double req_p = std::max(pareto_dmin * (1.0 + delay_slack), delay_target);
        cover(req_p);
        for (int round = 0; round < 2; round++) {
            rebuild_refs();
            std::vector<double> tot(N, 0.0);
            for (int v = 1; v < N; v++) tot[v] = (double)(refs[2 * v] + refs[2 * v + 1]);
            for (int v = 0; v < N; v++) est[v] = std::max(1.0, tot[v]);
            if (!forward()) return R;
            cover(req_p);
        }
    }

    // ---- exact-area recovery
    rebuild_refs();
    if (recovery_passes) {
        double req_out = INF;
        if (delay_obj) { req_out = 0.0; for (int l : roots) req_out = std::max(req_out, arr[(l >> 1) * 2 + (l & 1)]);
            if (pareto_dmin >= 0) req_out = pareto_dmin;                       // Pareto DP: D_min is the true fastest arrival, not the cover's
            R.dmin = req_out;
            req_out = area_seed ? delay_target : std::max(req_out * (1.0 + delay_slack), delay_target);
            R.dreq = req_out;
        }
        for (int pass = 0; pass < recovery_passes; pass++) {
            rebuild_refs();
            std::vector<double> req;
            if (req_out != INF) {
                req.assign(2 * (size_t)N, INF);
                for (int l : roots) { size_t k = (size_t)(l >> 1) * 2 + (l & 1); req[k] = std::min(req[k], req_out); }
                auto propagate = [&](size_t key) {
                    if (refs[key] <= 0) return;
                    const Cand& cd = choice[key];
                    for (int i = 0; i < cd.nf; i++)
                        req[cd.fin[i]] = std::min(req[cd.fin[i]], req[key] - cand_delay(cd));
                };
                if (L.power_priority) {
                    for (auto it = order.rbegin(); it != order.rend(); ++it) {
                        const size_t key = 2 * (size_t)*it;
                        const int first = choice[key].kind == C_INV ? 0 : 1;
                        propagate(key + first);
                        propagate(key + (first ^ 1));
                    }
                } else {
                    for (int v = N - 1; v >= 1; --v) {
                        propagate(2 * (size_t)v + 1);
                        propagate(2 * (size_t)v);
                    }
                }
            }
            int changed = 0;
            for (int v : order) {
                for (int ph = 0; ph < 2; ph++) {
                    size_t key = 2 * (size_t)v + ph;
                    if (refs[key] == 0) continue;
                    Cand cur = choice[key]; int cur_idx = choice_idx[key];
                    for (int i = 0; i < cur.nf; i++) deref(cur.fin[i]);
                    // pool: cands[key] followed by an inverter bridge when the other phase is not itself an inverter
                    int npool = (int)cands[key].size();
                    bool add_inv = choice[2 * (size_t)v + (1 - ph)].kind != C_INV;
                    bool hb = false; double bar = 0, bao = 0; int bi = -2; Cand bc;
                    for (int pi = 0; pi < npool + (add_inv ? 1 : 0); pi++) {
                        Cand cd = pi < npool ? cands[key][pi] : mk_inv(v, ph);
                        int idx = pi < npool ? pi : -1;
                        double a_in = 0.0;
                        for (int i = 0; i < cd.nf; i++) if (arr[cd.fin[i]] > a_in) a_in = arr[cd.fin[i]];
                        double a_out = a_in + cand_delay(cd);
                        double rq = req_out != INF ? req[key] : INF;
                        bool is_cur = (idx >= 0 && idx == cur_idx);
                        if (a_out > rq + 1e-12 && !is_cur) continue;
                        double ar = cand_area(cd);
                        for (int i = 0; i < cd.nf; i++) ar += ref(cd.fin[i]);
                        for (int i = 0; i < cd.nf; i++) deref(cd.fin[i]);
                        if (!hb || ar < bar || (ar == bar && a_out < bao)) { hb = true; bar = ar; bao = a_out; bi = idx; bc = cd; }
                    }
                    bool unchanged;
                    if (!hb) { bc = cur; bi = cur_idx; bao = arr[key]; unchanged = true; }
                    else unchanged = (bi >= 0 && bi == cur_idx);
                    if (!unchanged) changed++;
                    choice[key] = bc; choice_idx[key] = bi; arr[key] = bao;
                    for (int i = 0; i < choice[key].nf; i++) ref(choice[key].fin[i]);
                }
            }
            if (!changed) break;
        }
        rebuild_refs();
    }
    return R;
}

}  // namespace evo
