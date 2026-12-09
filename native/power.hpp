// power.hpp -- switching-activity estimation and the power model shared by the mapper, the sizer and the reports (v12).
//
//   Dynamic power of a net      P = 0.5 * alpha * C * Vdd^2 * f         (alpha = toggles per clock cycle, C incl. pin caps + wire + port load)
//   Leakage of a cell           from the Liberty cell_leakage_power
//   Units: C in pF, Vdd in V, f in MHz  ->  P in uW;  leakage is converted to uW by `leak_scale` (nW -> uW = 1e-3).
//   Internal (short-circuit) power and clock-tree power are NOT modelled (the Liberty subset carries no internal_power tables) -- the
//   report says so.
//
//   compute_activity : bit-parallel Monte-Carlo.  State s ~ settled by `settle` random cycles, then one more cycle with every primary input
//                      toggled with probability `beta`; alpha(v) = fraction of the sampled (state, input) pairs on which node v differs between
//                      the two cycles.  beta = 0.5 reproduces independent random inputs; real designs toggle less (default 0.2).
//   PowerCtx         : handed to map_aig; turns the area-flow DP into an area + w_power * power-flow DP (exact decomposition: a cell's own
//                      leakage + sum over its pins of 0.5*alpha(leaf)*cap(pin)*Vdd^2*f, the pin caps it adds to the nets of its leaves).
#pragma once
#include <cstdint>
#include <vector>
#include "aig.hpp"

namespace evo {

struct PowerCtx {
    const float* alpha = nullptr;                    // per AIG var (toggles / cycle)
    const double* pcap = nullptr;                    // per map-lib cell: 6 pin capacitances (pF), pin j = fin[j]
    const double* leak = nullptr;                    // per map-lib cell: leakage in uW
    double k_dyn = 0.0;                              // 0.5 * Vdd^2 * f_MHz : uW per (pF * toggle/cycle)
    double wire_cap = 0.0015;                        // pF added per sink pin (same default as the STA)
    double w_power = 0.0;                            // exchange rate: um^2 charged per uW
    double cut_w_delay = 0.0;                        // cut-priority weight: extra score per unit of leaf arrival (0 = unchanged ranking)
    double inv_leak = 0.0, inv_cap = 0.0;            // inverter cell (map-lib index `inv`)
    bool on() const { return alpha != nullptr && w_power != 0.0; }
};

// Monte-Carlo activity of every AIG var.  nwords * 64 sampled (state, input) pairs.  alpha has size() entries.
inline void compute_activity(const Aig& g, int nwords, double beta, int settle, uint64_t seed, std::vector<float>& alpha) {
    const int N = g.size();
    alpha.assign(N, 0.0f);
    if (N <= 1) return;
    std::vector<uint16_t> cnt(N, 0);
    std::vector<uint64_t> A(N, 0), B(N, 0);
    uint64_t s = seed ? seed : 0x9E3779B97F4A7C15ull;
    auto rnd = [&]() { s ^= s << 13; s ^= s >> 7; s ^= s << 17; return s; };
    auto bern = [&]() {                                   // 64 independent Bernoulli(beta) bits (beta quantised to 1/256)
        int q = (int)std::lround(beta * 256.0); if (q <= 0) return (uint64_t)0; if (q >= 256) return ~(uint64_t)0;
        uint64_t out = 0;
        for (int b = 0; b < 64; b += 8) { uint64_t r = rnd(); for (int k = 0; k < 8; k++) { if ((int)((r >> (8 * k)) & 255) < q) out |= 1ull << (b + k); } }
        return out;
    };
    auto eval = [&](std::vector<uint64_t>& V) {
        for (int v = 1; v < N; v++) if (g.f0[v] != 0) {
            int a = g.f0[v], b = g.f1[v];
            uint64_t x = V[a >> 1] ^ ((a & 1) ? ~0ull : 0), y = V[b >> 1] ^ ((b & 1) ? ~0ull : 0);
            V[v] = x & y;
        }
    };
    auto lit = [&](const std::vector<uint64_t>& V, int l) { return V[l >> 1] ^ ((l & 1) ? ~0ull : 0); };
    std::vector<uint64_t> state(g.nl, 0);
    for (int j = 0; j < g.nl; j++) state[j] = rnd();
    for (int w = 0; w < nwords; w++) {
        // settle the registers over a few random cycles
        for (int c = 0; c < settle && g.nl; c++) {
            for (int i = 0; i < g.ni; i++) A[1 + i] = rnd();
            for (int j = 0; j < g.nl; j++) A[1 + g.ni + j] = state[j];
            eval(A);
            for (int j = 0; j < g.nl; j++) state[j] = g.nexts[j] >= 0 ? lit(A, g.nexts[j]) : 0;
        }
        for (int i = 0; i < g.ni; i++) { A[1 + i] = rnd(); B[1 + i] = A[1 + i] ^ bern(); }
        for (int j = 0; j < g.nl; j++) A[1 + g.ni + j] = state[j];
        eval(A);
        for (int j = 0; j < g.nl; j++) B[1 + g.ni + j] = g.nexts[j] >= 0 ? lit(A, g.nexts[j]) : 0;      // next state (steady-state toggle of Q = toggle of D)
        eval(B);
        for (int v = 1; v < N; v++) cnt[v] += (uint16_t)__builtin_popcountll(A[v] ^ B[v]);
        for (int j = 0; j < g.nl; j++) state[j] = B[1 + g.ni + j];
    }
    double inv = 1.0 / (64.0 * nwords);
    for (int v = 1; v < N; v++) alpha[v] = (float)(cnt[v] * inv);
}

}  // namespace evo
