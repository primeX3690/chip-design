// bridge.hpp -- C++ side of the hierarchical / streaming flows.
//   * stamp_template : copy a template AIG into a destination arena (instantiate a module): inputs of the template are wired to given
//                      destination literals, outputs come back as destination literals.  O(template) per instance at native speed.
//   * gen_csa_block  : rows [r0,r1) of an unsigned n x n carry-save ARRAY multiplier built directly in the packed arena (no per-node Python
//                      object), plus the final carry-propagate block.  Every middle block has the identical structure, so identical blocks
//                      are recognised by aig_signature() and synthesised once.
//   * aig_signature  : 128-bit content hash of (inputs, nodes, outputs) for dedup.
// Port order of a CSA block (inputs):  a[0..n)  b[r0..r1)  [S_in[0..n) C_in[0..n) when r0 > 0]
//                         (outputs):   p[max(r0-1,0)..r1-2] (only rows whose product bit is final)  S_out[0..n)  C_out[0..n)
// Final block (inputs): S_in[0..n) C_in[0..n)     (outputs): p[n-1] p[n..2n-1]
#pragma once
#include <vector>
#include "aig.hpp"

namespace evo {

inline void stamp_template(Aig& dst, const Aig& t, const int* in_lits, int* out_lits, int* range) {
    range[0] = dst.size();
    std::vector<int> m(t.size(), 0);
    for (int i = 0; i < t.ni; i++) m[1 + i] = in_lits[i];
    for (int v = 1 + t.ni; v < t.size(); v++)
        if (t.is_and(v)) m[v] = dst.AND(m[t.f0[v] >> 1] ^ (t.f0[v] & 1), m[t.f1[v] >> 1] ^ (t.f1[v] & 1));
    for (size_t i = 0; i < t.outs.size(); i++) out_lits[i] = m[t.outs[i] >> 1] ^ (t.outs[i] & 1);
    range[1] = dst.size();
}

inline int g_xor(Aig& g, int a, int b) { return g.AND(g.AND(a, b ^ 1) ^ 1, g.AND(a ^ 1, b) ^ 1) ^ 1; }
inline int g_or(Aig& g, int a, int b) { return g.AND(a ^ 1, b ^ 1) ^ 1; }
inline void g_fa(Aig& g, int a, int b, int c, int& s, int& co) {
    int t = g_xor(g, a, b); s = g_xor(g, t, c); co = g_or(g, g.AND(a, b), g.AND(t, c));
}

// kind 0: rows [r0, r1) ; kind 1: final adder block
inline Aig gen_csa_block(int n, int r0, int r1, int kind) {
    Aig g; g.reserve((size_t)n * 12 * (kind ? 1 : (r1 - r0)) + 64);
    if (kind == 1) {
        std::vector<int> S(n), C(n);
        for (int j = 0; j < n; j++) S[j] = g.new_input();
        for (int j = 0; j < n; j++) C[j] = g.new_input();
        g.outs.push_back(S[0]);                                        // p[n-1]
        int carry = 0;
        for (int k = 0; k < n; k++) {
            int x = (k < n - 1) ? S[k + 1] : 0, y = C[k], s, co;
            g_fa(g, x, y, carry, s, co); g.outs.push_back(s); carry = co;
        }
        return g;
    }
    std::vector<int> a(n), b(r1 - r0), S(n, 0), C(n, 0);
    for (int j = 0; j < n; j++) a[j] = g.new_input();
    for (int i = 0; i < r1 - r0; i++) b[i] = g.new_input();
    if (r0 > 0) { for (int j = 0; j < n; j++) S[j] = g.new_input(); for (int j = 0; j < n; j++) C[j] = g.new_input(); }
    for (int i = r0; i < r1; i++) {
        if (i == 0) { for (int j = 0; j < n; j++) { S[j] = g.AND(a[j], b[0]); C[j] = 0; } continue; }
        g.outs.push_back(S[0]);                                        // p[i-1] = S_{i-1}[0]
        std::vector<int> S2(n), C2(n);
        for (int j = 0; j < n; j++) {
            int pp = g.AND(a[j], b[i - r0]), sprev = (j + 1 < n) ? S[j + 1] : 0, s, co;
            g_fa(g, pp, sprev, C[j], s, co); S2[j] = s; C2[j] = co;
        }
        S.swap(S2); C.swap(C2);
    }
    for (int j = 0; j < n; j++) g.outs.push_back(S[j]);
    for (int j = 0; j < n; j++) g.outs.push_back(C[j]);
    return g;
}

inline void aig_signature(const Aig& g, uint64_t out[2]) {
    uint64_t h1 = 0x9E3779B97F4A7C15ull ^ (uint64_t)g.ni, h2 = 0xC2B2AE3D27D4EB4Full ^ (uint64_t)g.outs.size();
    auto mix = [&](uint64_t x) { h1 = (h1 ^ x) * 0x100000001B3ull; h1 ^= h1 >> 29; h2 = (h2 + x * 0x9E3779B97F4A7C15ull) ; h2 ^= h2 >> 31; h2 *= 0xBF58476D1CE4E5B9ull; };
    for (int v = 1; v < g.size(); v++) if (g.is_and(v)) { mix(((uint64_t)(uint32_t)g.f0[v] << 32) | (uint32_t)g.f1[v]); }
    for (int o : g.outs) mix((uint64_t)(uint32_t)o | (1ull << 40));
    out[0] = h1; out[1] = h2;
}

}  // namespace evo
