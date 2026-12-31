// sta.hpp -- C++17 static timing analysis (NLDM, rise/fall, unateness-aware, single ideal clock) and gate sizing.
//
//  * Sta           : exact port of evohdl/eda/sta.py::analyze (same table interpolation/extrapolation, same arc/edge rules,
//                    same endpoint rules) + a backward required-time pass, so every net/cell has a slack.  Parity-tested.
//  * Sizer::lr     : Lagrangian-relaxation sizing.  L(x, lambda) = sum area + sum lambda_g * (arrival through g)/T.  Per outer
//                    iteration: one full STA, multiplier update lambda_g <- clamp(lambda_g * exp(-eta_k * slack_g / T)), then a
//                    local-refinement sweep: every gate picks the drive strength minimising
//                       area/Aavg + W * lambda_g * dArrival_g/T + W * sum_{fanin drivers f} lambda_f * dDelay_f(load change)/T.
//                    The best timing-feasible snapshot is kept; an exact greedy repair closes the last violations and a
//                    slack-bounded downsizing pass (batched, verified by STA, rolled back on violation) recovers area.
//  * Sizer::greedy : exact-trial greedy (replacement for the Python sizing.size_for_timing, which never swapped anything).
// Everything is deterministic: no hashing, no randomness, ties broken by (area, index).
#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <vector>
#include "simd.hpp"

namespace evo {

struct TTable { int n1 = 0, n2 = 0; std::vector<double> x1, x2, v; };

inline void tseg(const std::vector<double>& ax, double val, int& i0, int& i1, double& t) {
    int n = (int)ax.size();
    if (n == 1) { i0 = i1 = 0; t = 0.0; return; }
    if (val <= ax[0]) { i0 = 0; i1 = 1; t = 0.0; return; }
    if (val >= ax[n - 1]) { i0 = n - 2; i1 = n - 1; t = (val - ax[n - 2]) / (ax[n - 1] - ax[n - 2]); return; }
    for (int k = 0; k < n - 1; k++) if (ax[k] <= val && val <= ax[k + 1]) { i0 = k; i1 = k + 1; t = (val - ax[k]) / (ax[k + 1] - ax[k]); return; }
    i0 = 0; i1 = 1; t = 0.0;
}
inline double tlookup(const TTable& T, double x, double y) {
    int i0, i1, j0, j1; double tx, ty;
    tseg(T.x1, x, i0, i1, tx); tseg(T.x2, y, j0, j1, ty);
    auto V = [&](int i, int j) { return T.v[(size_t)i * T.n2 + j]; };
    double a = V(i0, j0) * (1 - ty) + V(i0, j1) * ty, b = V(i1, j0) * (1 - ty) + V(i1, j1) * ty;
    return a * (1 - tx) + b * tx;
}

struct TArc { int8_t sense = 2; bool ok = false; int tab[4] = {-1, -1, -1, -1}; };      // tab: cell_rise, cell_fall, rise_transition, fall_transition
struct TCell {
    double area = 0, leak = 0; bool ff = false; int nin = 0; double cap[6] = {0, 0, 0, 0, 0, 0};
    TArc arc[6]; TArc clkq; int su[2] = {-1, -1}; int hold[2] = {-1, -1}; int fam = -1;
};
struct TLib { std::vector<TTable> tabs; std::vector<TCell> cells; std::vector<std::vector<int>> fam;   // fam[id] = members sorted by (area, index)
              std::vector<double> recovery_hold, recovery_cap, recovery_slew;
              const TTable* T(int i) const { return &tabs[i]; } };

struct TNl {
    int nnets = 0, nc = 0, nff = 0;
    std::vector<int> type, in, out;                 // comb cells: type; 6 input nets each; output net
    std::vector<int> fftype, ffq, ffd;
    std::vector<int> in_ids; std::vector<double> in_delay;
    std::vector<int> out_ids; std::vector<double> out_delay, out_load;
    // v12 (all optional, empty = the v11 behaviour bit for bit): per-input slew, extra lumped load per net (pF; ILM: pin caps of the logic that
    // was cut away), switching activity per net (toggles / cycle) for the power-aware sizer and the power report
    std::vector<double> in_slew; std::vector<double> net_extra; std::vector<float> alpha;
    std::vector<double> net_delay;
    std::vector<uint8_t> protected_cells;            // empty on ordinary tiles; set for immutable comb instances
};
struct TCons { double period = 10, unc = 0, in_slew = 0.05, wire_cap = 0.0015; };

static const double WIRE_DEFAULT = 0.0015;          // sta.WIRE_CAP_PER_FANOUT, used for nets without any recorded load
static const double TINF = std::numeric_limits<double>::infinity();

struct Sta {
    const TLib* L = nullptr; const TNl* N = nullptr; TCons C;
    std::vector<int> topo;                           // comb cells in dependency order
    std::vector<int> sstart, scell, spin;            // CSR: net -> (cell, pin) comb sinks
    std::vector<int> drv;                            // net -> comb driver cell or -1
    std::vector<size_t> doff;                        // per cell offset into dly (nin*4 entries each)
    std::vector<double> load; std::vector<uint8_t> hasl;
    std::vector<double> arr, slew, req; std::vector<uint8_t> ok;      // [2*net+e]
    std::vector<int> pred; std::vector<int8_t> pred_ie;              // pred: cell*6+pin, -1 ff launch, -2 start/default
    std::vector<double> dly;
    std::vector<double> ep_slack;                    // outputs first, then flops
    double wns = 0, tns = 0, min_period = 0; int worst_ep = -1;

    void prepare(const TLib& l, const TNl& n, const TCons& c) {
        L = &l; N = &n; C = c;
        int nn = n.nnets;
        std::vector<int> cnt(nn + 1, 0);
        drv.assign(nn, -1);
        for (int c2 = 0; c2 < n.nc; c2++) { drv[n.out[c2]] = c2; int m = L->cells[n.type[c2]].nin; for (int p = 0; p < m; p++) cnt[n.in[c2 * 6 + p] + 1]++; }
        sstart.assign(nn + 1, 0);
        for (int i = 0; i < nn; i++) sstart[i + 1] = sstart[i] + cnt[i + 1];
        scell.assign(sstart[nn], 0); spin.assign(sstart[nn], 0);
        std::vector<int> pos(sstart.begin(), sstart.end() - 1);
        for (int c2 = 0; c2 < n.nc; c2++) { int m = L->cells[n.type[c2]].nin; for (int p = 0; p < m; p++) { int k = pos[n.in[c2 * 6 + p]]++; scell[k] = c2; spin[k] = p; } }
        // Kahn, FIFO in index order
        std::vector<int> indeg(n.nc, 0), q; q.reserve(n.nc);
        for (int c2 = 0; c2 < n.nc; c2++) { int m = L->cells[n.type[c2]].nin; for (int p = 0; p < m; p++) if (drv[n.in[c2 * 6 + p]] >= 0) indeg[c2]++; }
        for (int c2 = 0; c2 < n.nc; c2++) if (!indeg[c2]) q.push_back(c2);
        for (size_t h = 0; h < q.size(); h++) {
            int c2 = q[h];
            int o = n.out[c2];
            for (int k = sstart[o]; k < sstart[o + 1]; k++) if (--indeg[scell[k]] == 0) q.push_back(scell[k]);
        }
        topo.swap(q);
        loop_free = (int)topo.size() == n.nc;
        doff.assign(n.nc + 1, 0);
        for (int c2 = 0; c2 < n.nc; c2++) doff[c2 + 1] = doff[c2] + (size_t)L->cells[n.type[c2]].nin * 4;
    }
    bool loop_free = true;

    void compute_loads(const std::vector<int>& type) {
        int nn = N->nnets;
        load.assign(nn, 0.0); hasl.assign(nn, 0);
        double wc = C.wire_cap;
        for (int c2 = 0; c2 < N->nc; c2++) { const TCell& tc = L->cells[type[c2]]; for (int p = 0; p < tc.nin; p++) { int n2 = N->in[c2 * 6 + p]; load[n2] += tc.cap[p] + wc; hasl[n2] = 1; } }
        for (int f = 0; f < N->nff; f++) { const TCell& tc = L->cells[N->fftype[f]]; int n2 = N->ffd[f]; load[n2] += tc.cap[0] + wc; hasl[n2] = 1; }
        for (size_t o = 0; o < N->out_ids.size(); o++) { int n2 = N->out_ids[o]; load[n2] += N->out_load[o]; hasl[n2] = 1; }
        if (!N->net_extra.empty()) for (int n2 = 0; n2 < nn; n2++) if (N->net_extra[n2] != 0.0) { load[n2] += N->net_extra[n2]; hasl[n2] = 1; }
    }
    inline double Lnet(int net) const { return hasl[net] ? load[net] : WIRE_DEFAULT; }
    inline double Wnet(int net) const { return N->net_delay.empty() ? 0.0 : N->net_delay[net]; }

    // forward pass. `type` = current cell types (the netlist's type vector may be modified by sizers).
    void run(const std::vector<int>& type, bool recompute_loads = true) {
        int nn = N->nnets; const double isl = C.in_slew;
        if (recompute_loads) compute_loads(type);
        arr.assign(2 * (size_t)nn, 0.0); slew.assign(2 * (size_t)nn, 0.0); ok.assign(2 * (size_t)nn, 0);
        pred.assign(2 * (size_t)nn, -2); pred_ie.assign(2 * (size_t)nn, 0);
        dly.assign(doff[N->nc], std::numeric_limits<double>::quiet_NaN());
        auto setn = [&](int net, double a, double s) { for (int e = 0; e < 2; e++) { arr[2 * net + e] = a; slew[2 * net + e] = s; ok[2 * net + e] = 1; pred[2 * net + e] = -2; } };
        for (size_t i = 0; i < N->in_ids.size(); i++) setn(N->in_ids[i], N->in_delay[i], N->in_slew.empty() ? isl : N->in_slew[i]);
        setn(0, 0.0, 0.0); setn(1, 0.0, 0.0);
        for (int f = 0; f < N->nff; f++) eval_launch(f);
        for (int c2 : topo) eval_cell(c2, type[c2]);
        endpoints();
    }
    void eval_launch(int f) {
        const double isl = C.in_slew;
        const TCell& tc = L->cells[N->fftype[f]];
        const int q = N->ffq[f];
        const double Lq = Lnet(q);
        for (int e = 0; e < 2; e++) {
            double d = 0.1, s = isl;
            if (tc.clkq.ok && tc.clkq.tab[e] >= 0) { d = tlookup(L->tabs[tc.clkq.tab[e]], isl, Lq); s = tc.clkq.tab[2 + e] >= 0 ? tlookup(L->tabs[tc.clkq.tab[2 + e]], isl, Lq) : isl; }
            arr[2 * q + e] = d; slew[2 * q + e] = s; ok[2 * q + e] = 1; pred[2 * q + e] = -1;
        }
    }
    void endpoints() {
        const double isl = C.in_slew;
        ep_slack.clear(); wns = TINF; tns = 0; worst_ep = -1;
        auto add_ep = [&](double sl) { ep_slack.push_back(sl); if (sl < wns) { wns = sl; worst_ep = (int)ep_slack.size() - 1; } tns += std::min(0.0, sl); };
        for (size_t o = 0; o < N->out_ids.size(); o++) {
            int net = N->out_ids[o];
            double ar = ok[2 * net] ? arr[2 * net] : 0.0, af = ok[2 * net + 1] ? arr[2 * net + 1] : 0.0;
            double a = std::max(ar, af);
            add_ep(C.period - N->out_delay[o] - C.unc - (N->net_delay.empty() ? a : a + Wnet(net)));
        }
        for (int f = 0; f < N->nff; f++) {
            const TCell& tc = L->cells[N->fftype[f]]; int net = N->ffd[f]; double w = TINF; bool any = false;
            for (int e = 0; e < 2; e++) {
                if (!ok[2 * net + e]) continue;
                double su = 0.0; if (tc.su[e] >= 0) su = tlookup(L->tabs[tc.su[e]], slew[2 * net + e], isl);
                double at = arr[2 * net + e];
                if (!N->net_delay.empty()) at += Wnet(net);
                w = std::min(w, C.period - su - C.unc - at); any = true;
            }
            if (any) add_ep(w);
        }
        if (ep_slack.empty()) { wns = 0; min_period = 0; } else min_period = C.period - wns;
    }
    // delay/slew of one arc pair for candidate cell type `ct` (pin p, output edge oe, input edge ie) -> d, s
    inline bool arc_ds(const TCell& tc, int p, int oe, int ie, double sin, double Lout, double& d, double& s) const {
        const TArc& a = tc.arc[p];
        if (!a.ok) return false;
        if (a.sense == 0 && oe != ie) return false;
        if (a.sense == 1 && oe == ie) return false;
        if (a.tab[oe] < 0) return false;
        d = tlookup(L->tabs[a.tab[oe]], sin, Lout);
        s = a.tab[2 + oe] >= 0 ? tlookup(L->tabs[a.tab[2 + oe]], sin, Lout) : sin;
        return true;
    }
    void eval_cell(int c2, int ct) {
        const TCell& tc = L->cells[ct]; int out = N->out[c2]; double Lo = Lnet(out);
        bool has[2] = {false, false}; double ba[2] = {0, 0}, bs[2] = {0, 0}; int bp[2] = {0, 0}; int bie[2] = {0, 0};
        for (int p = 0; p < tc.nin; p++) {
            const TArc& a = tc.arc[p]; if (!a.ok) continue;
            int in = N->in[c2 * 6 + p];
            if (!ok[2 * in]) { for (int e = 0; e < 2; e++) { arr[2 * in + e] = 0.0; slew[2 * in + e] = C.in_slew; ok[2 * in + e] = 1; pred[2 * in + e] = -2; } }
            static const int PAIRS[3][4][2] = {{{0, 0}, {1, 1}, {-1, -1}, {-1, -1}}, {{0, 1}, {1, 0}, {-1, -1}, {-1, -1}}, {{0, 0}, {0, 1}, {1, 0}, {1, 1}}};
#if EVO_AVX2 && defined(EVO_SIMD_NLDM)     // opt-in (-DEVO_SIMD_NLDM): measured SLOWER than the scalar loop on the dev CPU (gather overhead on 4-lane batches of tiny tables); kept for CPUs where it wins
            {   // v12: all (output edge, input edge) pairs of this arc: delay and slew lookups batched, 4 NLDM interpolations per iteration (bit-identical to the scalar path)
                simd::NldmReq rq[8]; int nr = 0, coe[4], cie[4], cd[4], cs[4], nco = 0;
                for (int k = 0; k < 4; k++) {
                    int oe = PAIRS[a.sense][k][0], ie = PAIRS[a.sense][k][1]; if (oe < 0) break;
                    if (a.sense == 0 && oe != ie) continue; if (a.sense == 1 && oe == ie) continue; if (a.tab[oe] < 0) continue;
                    const TTable& td = L->tabs[a.tab[oe]]; rq[nr] = {td.x1.data(), td.n1, td.x2.data(), td.n2, td.v.data(), slew[2 * in + ie], Lo}; cd[nco] = nr++;
                    if (a.tab[2 + oe] >= 0) { const TTable& ts = L->tabs[a.tab[2 + oe]]; rq[nr] = {ts.x1.data(), ts.n1, ts.x2.data(), ts.n2, ts.v.data(), slew[2 * in + ie], Lo}; cs[nco] = nr++; } else cs[nco] = -1;
                    coe[nco] = oe; cie[nco] = ie; nco++;
                }
                double rv[8]; simd::nldm_batch(nr, rq, rv);
                for (int q = 0; q < nco; q++) {
                    int oe = coe[q], ie = cie[q]; double d = rv[cd[q]], s = cs[q] >= 0 ? rv[cs[q]] : slew[2 * in + ie];
                    if (!N->net_delay.empty()) d += Wnet(in);
                    dly[doff[c2] + (size_t)p * 4 + oe * 2 + ie] = d;
                    double aa = arr[2 * in + ie] + d;
                    if (!has[oe] || aa > ba[oe]) { has[oe] = true; ba[oe] = aa; bs[oe] = s; bp[oe] = p; bie[oe] = ie; }
                }
            }
#else
            for (int k = 0; k < 4; k++) {
                int oe = PAIRS[a.sense][k][0], ie = PAIRS[a.sense][k][1]; if (oe < 0) break;
                double d, s; if (!arc_ds(tc, p, oe, ie, slew[2 * in + ie], Lo, d, s)) continue;
                if (!N->net_delay.empty()) d += Wnet(in);
                dly[doff[c2] + (size_t)p * 4 + oe * 2 + ie] = d;
                double aa = arr[2 * in + ie] + d;
                if (!has[oe] || aa > ba[oe]) { has[oe] = true; ba[oe] = aa; bs[oe] = s; bp[oe] = p; bie[oe] = ie; }
            }
#endif
        }
        for (int oe = 0; oe < 2; oe++) if (has[oe]) { arr[2 * out + oe] = ba[oe]; slew[2 * out + oe] = bs[oe]; ok[2 * out + oe] = 1; pred[2 * out + oe] = c2 * 6 + bp[oe]; pred_ie[2 * out + oe] = (int8_t)bie[oe]; }
    }
    // backward required times from the endpoints through the stored arc delays
    void backward(const std::vector<int>& type) {
        int nn = N->nnets; req.assign(2 * (size_t)nn, TINF);
        for (size_t o = 0; o < N->out_ids.size(); o++) { int net = N->out_ids[o]; double r = C.period - N->out_delay[o] - C.unc; for (int e = 0; e < 2; e++) req[2 * net + e] = std::min(req[2 * net + e], r); }
        for (int f = 0; f < N->nff; f++) {
            const TCell& tc = L->cells[N->fftype[f]]; int net = N->ffd[f];
            for (int e = 0; e < 2; e++) { if (!ok[2 * net + e]) continue; double su = 0.0; if (tc.su[e] >= 0) su = tlookup(L->tabs[tc.su[e]], slew[2 * net + e], C.in_slew); req[2 * net + e] = std::min(req[2 * net + e], C.period - su - C.unc); }
        }
        for (int i = (int)topo.size() - 1; i >= 0; i--) {
            int c2 = topo[i]; const TCell& tc = L->cells[type[c2]]; int out = N->out[c2];
            for (int p = 0; p < tc.nin; p++) {
                int in = N->in[c2 * 6 + p];
                for (int oe = 0; oe < 2; oe++) { double ro = req[2 * out + oe]; if (ro == TINF) continue;
                    for (int ie = 0; ie < 2; ie++) { double d = dly[doff[c2] + (size_t)p * 4 + oe * 2 + ie]; if (std::isnan(d)) continue; req[2 * in + ie] = std::min(req[2 * in + ie], ro - d); } }
            }
        }
    }
    inline double net_slack(int net, int e) const { return (ok[2 * net + e] && req[2 * net + e] != TINF) ? req[2 * net + e] - arr[2 * net + e] : TINF; }
    double cell_slack(int c2) const { int o = N->out[c2]; return std::min(net_slack(o, 0), net_slack(o, 1)); }
    // comb cells along the worst path (endpoint -> start order reversed to start -> endpoint); stage delay per cell
    void critical_cells(std::vector<int>& cells, std::vector<double>& stage) const {
        cells.clear(); stage.clear();
        if (worst_ep < 0) return;
        int net = -1, e = 0;
        size_t ne = N->out_ids.size();
        if ((size_t)worst_ep < ne) {
            net = N->out_ids[worst_ep]; e = (ok[2 * net] ? arr[2 * net] : 0.0) >= (ok[2 * net + 1] ? arr[2 * net + 1] : 0.0) ? 0 : 1;
        } else {
            int k = 0, f; for (f = 0; f < N->nff; f++) { bool any = ok[2 * N->ffd[f]] || ok[2 * N->ffd[f] + 1]; if (any) { if (k == worst_ep - (int)ne) break; k++; } }
            if (f >= N->nff) return;
            net = N->ffd[f]; e = (ok[2 * net] && (!ok[2 * net + 1] || arr[2 * net] >= arr[2 * net + 1])) ? 0 : 1;
        }
        while (true) {
            int p = pred[2 * net + e];
            if (p < 0) break;
            int c2 = p / 6, pin = p % 6, ie = pred_ie[2 * net + e]; int in = N->in[c2 * 6 + pin];
            cells.push_back(c2); stage.push_back(arr[2 * net + e] - arr[2 * in + ie]);
            net = in; e = ie;
        }
        std::reverse(cells.begin(), cells.end()); std::reverse(stage.begin(), stage.end());
    }
};

// ------------------------------------------------------------------------------------------------------------- sizing
struct SizeInfo { double p_before = 0, p_after = 0, area_before = 0, area_after = 0, wns_after = 0; int swaps = 0, iters = 0, sta_runs = 0; int met = 0; };

struct SizePower {                                    // v12 power-aware sizing (off by default)
    const float* alpha = nullptr;                       // per net toggles / cycle
    double k_dyn = 0.0;                                 // 0.5 * Vdd^2 * f_MHz
    double leak_scale = 1e-3;                           // library leakage unit -> uW
    double w_power = 0.0;                               // weight of the normalised power term against the normalised area term
    bool on() const { return alpha != nullptr && w_power != 0.0; }
};

struct Sizer {
    SizePower pw; double lrW = 100.0, lrEta = 6.0;                // LR step-size knobs (the AI tuner sets them)
    const TLib& L; const TNl& N; TCons C;
    std::vector<int> type;                           // current sizing (cell type per comb cell)
    Sta S, Tr; SizeInfo info;
    Sizer(const TLib& l, const TNl& n, const TCons& c, const int* t0) : L(l), N(n), C(c), type(t0, t0 + n.nc) { S.prepare(L, N, C); Tr.prepare(L, N, C); }

    double area() const { double a = 0; for (int c2 = 0; c2 < N.nc; c2++) a += L.cells[type[c2]].area; for (int f = 0; f < N.nff; f++) a += L.cells[N.fftype[f]].area; return a; }
    void sta() { S.run(type); info.sta_runs++; }
    const std::vector<int>& fam_of(int ct) const { return L.fam[L.cells[ct].fam]; }
    int rank_in_fam(int ct) const { const auto& f = fam_of(ct); for (size_t i = 0; i < f.size(); i++) if (f[i] == ct) return (int)i; return 0; }
    bool sizable(int ct) const { return L.cells[ct].fam >= 0 && L.fam[L.cells[ct].fam].size() > 1; }
    bool protected_cell(int c) const { return !N.protected_cells.empty() && N.protected_cells[c]; }
    // own switching + leakage power (uW) of cell type `tc` placed at comb cell c2: leakage + sum over pins of 0.5*alpha(net)*(pin cap + wire)*Vdd^2*f
    double cpow(const TCell& tc, int c2) const {
        double p = tc.leak * pw.leak_scale;
        for (int q = 0; q < tc.nin; q++) p += pw.k_dyn * (double)pw.alpha[N.in[c2 * 6 + q]] * (tc.cap[q] + C.wire_cap);
        return p;
    }
    double pavg(const std::vector<int>& t) const { double s = 0; for (int c2 = 0; c2 < N.nc; c2++) s += cpow(L.cells[t[c2]], c2); s = N.nc ? s / N.nc : 1.0; return s > 1e-12 ? s : 1.0; }

    // ---- exact-trial greedy: top_k critical cells x next 2 larger drives, keep the best gain per area
    int greedy(double target_period, int max_iter, int top_k, double min_gain) {
        int swaps = 0;
        sta();
        for (int it = 0; it < max_iter; it++) {
            double cur = S.min_period;
            if (target_period > 0 && cur <= target_period) break;
            std::vector<int> pc; std::vector<double> st; S.critical_cells(pc, st);
            std::vector<int> ord(pc.size()); for (size_t i = 0; i < ord.size(); i++) ord[i] = (int)i;
            std::stable_sort(ord.begin(), ord.end(), [&](int a, int b) { return st[a] > st[b]; });
            double best = 0.0; int bc = -1, bt = -1;
            int tried = 0;
            for (int oi : ord) {
                if (tried >= top_k) break;
                int c2 = pc[oi]; int old = type[c2];
                if (protected_cell(c2) || !sizable(old)) continue;
                tried++;
                const auto& fm = fam_of(old); int cnt = 0;
                for (int sib : fm) {
                    if (L.cells[sib].area <= L.cells[old].area) continue;
                    if (cnt++ >= 2) break;
                    type[c2] = sib; Tr.run(type); info.sta_runs++; type[c2] = old;
                    double gain = cur - Tr.min_period;
                    double score = gain / std::max(L.cells[sib].area - L.cells[old].area, 1e-6);
                    if (gain > min_gain && score > best) { best = score; bc = c2; bt = sib; }
                }
            }
            if (bc < 0) break;
            type[bc] = bt; swaps++; sta();
        }
        return swaps;
    }

    // ---- Lagrangian relaxation
    // returns true when the target period is met.  lam: one multiplier per comb cell.
    bool lr(double T, int iters, double W = 100.0, double eta0 = 6.0) {
        const int nc = N.nc;
        double Aavg = 0; for (int c2 = 0; c2 < nc; c2++) Aavg += L.cells[type[c2]].area; Aavg = nc ? Aavg / nc : 1.0; if (Aavg <= 0) Aavg = 1.0;
        const bool pon = pw.on(); const double Pavg = pon ? pavg(type) : 1.0;
        std::vector<double> lam(nc, 0.05);
        std::vector<int> best_type = type; double best_area = TINF; bool have_feas = false; double best_wns = -TINF; std::vector<int> wns_type = type;
        int stable = 0; double prev_area = -1;
        Sta& s = S;
        for (int k = 1; k <= iters; k++) {
            info.iters++;
            sta(); s.backward(type);
            double a_now = area();
            // wns is measured against C.period; slack against the target T is wns + (T - C.period)
            double shift = T - C.period;
            bool feas = (s.wns + shift) >= -1e-12;
            if (feas && a_now < best_area) { best_area = a_now; best_type = type; have_feas = true; }
            if (!have_feas && s.wns > best_wns) { best_wns = s.wns; wns_type = type; }
            if (feas) { if (prev_area >= 0 && std::fabs(a_now - prev_area) <= 1e-3 * a_now) stable++; else stable = 0; } else stable = 0;
            prev_area = a_now;
            if (stable >= 4) break;
            double eta = eta0 / std::sqrt((double)k);
            for (int c2 = 0; c2 < nc; c2++) {
                double sl = s.cell_slack(c2); if (sl == TINF) continue;
                double z = -eta * (sl + shift) / T; if (z > 2.0) z = 2.0; if (z < -2.0) z = -2.0;
                lam[c2] = std::min(1e4, std::max(1e-4, lam[c2] * std::exp(z)));
            }
            // local refinement sweep in topological order
            for (int c2 : s.topo) {
                int cur = type[c2]; if (protected_cell(c2) || !sizable(cur)) continue;
                const auto& fm = fam_of(cur);
                const TCell& cc = L.cells[cur]; int out = N.out[c2]; double Lo = s.Lnet(out);
                double cur_A[2], cand_A[2];
                // arrival through the gate for a candidate type (stale input arrivals/slews)
                auto through = [&](const TCell& tc, double Lout, double* A) {
                    A[0] = A[1] = -TINF;
                    for (int p = 0; p < tc.nin; p++) { if (!tc.arc[p].ok) continue; int in = N.in[c2 * 6 + p];
                        for (int oe = 0; oe < 2; oe++) for (int ie = 0; ie < 2; ie++) { double d, sl; if (!s.ok[2 * in + ie]) continue; if (!s.arc_ds(tc, p, oe, ie, s.slew[2 * in + ie], Lout, d, sl)) continue; A[oe] = std::max(A[oe], s.arr[2 * in + ie] + d); } }
                };
                through(cc, Lo, cur_A);
                double base_max = std::max(cur_A[0], cur_A[1]);
                double bestc = TINF; int bestt = cur;
                for (int cand : fm) {
                    const TCell& tc = L.cells[cand];
                    through(tc, Lo, cand_A);
                    double dA = (std::max(cand_A[0], cand_A[1]) - base_max); if (!(dA > -TINF / 2)) dA = 0.0;
                    double cost = tc.area / Aavg + W * lam[c2] * dA / T;
                    if (pon) cost += pw.w_power * cpow(tc, c2) / Pavg;
                    // effect of the changed input capacitance on the fanin drivers
                    for (int p = 0; p < tc.nin; p++) {
                        double dC = tc.cap[p] - cc.cap[p]; if (dC == 0.0) continue;
                        int in = N.in[c2 * 6 + p]; int f = s.drv[in]; if (f < 0) continue;
                        double worst = -TINF;
                        for (int e = 0; e < 2; e++) {
                            int pr = s.pred[2 * in + e]; if (pr < 0) continue; int pie = s.pred_ie[2 * in + e]; int pp = pr % 6;
                            const TCell& fc = L.cells[type[f]]; double d0, s0, d1, s1; double Ln = s.Lnet(in);
                            if (!s.arc_ds(fc, pp, e, pie, s.slew[2 * (N.in[f * 6 + pp]) + pie], Ln, d0, s0)) continue;
                            if (!s.arc_ds(fc, pp, e, pie, s.slew[2 * (N.in[f * 6 + pp]) + pie], Ln + dC, d1, s1)) continue;
                            worst = std::max(worst, d1 - d0);
                        }
                        if (worst > -TINF / 2) cost += W * lam[f] * worst / T;
                    }
                    if (cost < bestc - 1e-12 || (std::fabs(cost - bestc) <= 1e-12 && tc.area < L.cells[bestt].area)) { bestc = cost; bestt = cand; }
                }
                if (bestt != cur) {
                    const TCell& nc2 = L.cells[bestt];
                    for (int p = 0; p < nc2.nin; p++) { int in = N.in[c2 * 6 + p]; s.load[in] += nc2.cap[p] - cc.cap[p]; }
                    type[c2] = bestt;
                }
            }
        }
        sta();
        double shift = T - C.period;
        bool feas_now = (S.wns + shift) >= -1e-12;
        if (have_feas && !(feas_now && area() <= best_area)) { type = best_type; sta(); }
        else if (!have_feas && !feas_now) { type = wns_type; sta(); }
        return (S.wns + shift) >= -1e-12;
    }

    // ---- slack-bounded downsizing with STA verification (batched, rollback on violation)
    void recover(double T) {
        double shift = T - C.period;
        sta();
        if (S.wns + shift < -1e-12) return;
        const bool pon = pw.on(); double Aav = 0; for (int c2 = 0; c2 < N.nc; c2++) Aav += L.cells[type[c2]].area; Aav = N.nc ? Aav / N.nc : 1.0; if (Aav <= 0) Aav = 1.0;
        const double Pav = pon ? pavg(type) : 1.0;
        for (int round = 0; round < 12; round++) {
            S.backward(type);
            std::vector<std::pair<double, int>> cand;
            for (int c2 = 0; c2 < N.nc; c2++) {
                int cur = type[c2]; if (protected_cell(c2) || !sizable(cur)) continue;
                int r = rank_in_fam(cur); if (r == 0) continue;
                double sl = S.cell_slack(c2) + shift; if (sl == TINF || sl <= 0.02 * T) continue;
                if (pon) {   // power-aware order: biggest normalised (area + power) saving of the one-step downsize first
                    const TCell& cur_c = L.cells[cur]; const TCell& dn = L.cells[fam_of(cur)[r - 1]];
                    double ben = (cur_c.area - dn.area) / Aav + pw.w_power * (cpow(cur_c, c2) - cpow(dn, c2)) / Pav;
                    cand.push_back({-ben, c2});
                } else cand.push_back({-sl, c2});
            }
            if (cand.empty()) break;
            std::sort(cand.begin(), cand.end());
            size_t batch = std::max<size_t>(1, cand.size() / 4);
            bool progressed = false;
            while (batch >= 1) {
                std::vector<int> saved = type;
                for (size_t i = 0; i < batch && i < cand.size(); i++) { int c2 = cand[i].second; const auto& fm = fam_of(type[c2]); type[c2] = fm[rank_in_fam(type[c2]) - 1]; }
                sta();
                if (S.wns + shift >= -1e-12) { progressed = true; break; }
                type = saved; if (batch == 1) break; batch /= 2;
            }
            if (!progressed) { sta(); break; }
        }
        sta();
    }

    // main entry. target<=0: minimise the period (area-efficiency bounded); target>0: meet it with the least area.
    void run(double target, int iters, double area_per_delay, int use_greedy_polish) {
        info.area_before = area(); sta(); info.p_before = S.min_period;
        double a0 = info.area_before;
        if (target > 0) {
            const std::vector<int> type0 = type;
            if (S.min_period > target) lr(target, iters, lrW, lrEta);
            if (S.min_period > target && use_greedy_polish) greedy(target, 200, 6, 1e-6);
            if (S.min_period > target && pw.on()) {          // v12: a power weight must never cost timing closure -> redo the closure power-unaware
                type = type0; sta(); SizePower sv = pw; pw.w_power = 0.0;
                if (S.min_period > target) lr(target, iters, lrW, lrEta);
                if (S.min_period > target && use_greedy_polish) greedy(target, 200, 6, 1e-6);
                pw = sv;
            }
            recover(target);
        } else {
            double P = S.min_period, A = a0; std::vector<int> bestt = type;
            for (int round = 0; round < 12; round++) {
                double T = P * 0.97;
                std::vector<int> save = type;
                bool met = lr(T, iters, lrW, lrEta);
                if (!met && use_greedy_polish) { greedy(T, 100, 6, 1e-6); met = S.min_period <= T + 1e-12; }
                double Pn = S.min_period, An = area();
                double dP = (P - Pn) / P, dA = (An - A) / A;
                if (!(Pn < P - 1e-9) || (dA > 0 && dP > 0 && dA > area_per_delay * dP && round > 0)) { type = save; sta(); break; }
                P = Pn; A = An; bestt = type;
                if (!met) break;
            }
            type = bestt; sta();
        }
        info.p_after = S.min_period; info.area_after = area(); info.wns_after = S.wns;
        info.met = (target > 0) ? (S.min_period <= target + 1e-12) : 1;
    }
};

// ---------------------------------------------------------------------------------------------------------------------
// v12 power report over a sized netlist: dynamic = sum over nets of 0.5*alpha*C*Vdd^2*f (C = sink pin caps + wire per sink + port loads + extra),
// leakage = sum of cell leakage.  Returns uW.  Clock-tree and internal power are not modelled (no internal_power tables in the Liberty subset).
struct PowerRep { double dyn_uw = 0, leak_uw = 0, total_uw = 0, cap_pf = 0; };
inline PowerRep power_report(const TLib& L, const TNl& N, const std::vector<int>& type, const float* alpha, double k_dyn, double leak_scale, double wire_cap) {
    PowerRep r; std::vector<double> load(N.nnets, 0.0);
    for (int c2 = 0; c2 < N.nc; c2++) { const TCell& tc = L.cells[type[c2]]; r.leak_uw += tc.leak * leak_scale; for (int p = 0; p < tc.nin; p++) load[N.in[c2 * 6 + p]] += tc.cap[p] + wire_cap; }
    for (int f = 0; f < N.nff; f++) { const TCell& tc = L.cells[N.fftype[f]]; r.leak_uw += tc.leak * leak_scale; load[N.ffd[f]] += tc.cap[0] + wire_cap; }
    for (size_t o = 0; o < N.out_ids.size(); o++) load[N.out_ids[o]] += N.out_load[o];
    if (!N.net_extra.empty()) for (int n = 0; n < N.nnets; n++) load[n] += N.net_extra[n];
    for (int n = 2; n < N.nnets; n++) { r.dyn_uw += k_dyn * (double)alpha[n] * load[n]; r.cap_pf += load[n]; }
    r.total_uw = r.dyn_uw + r.leak_uw; return r;
}

}  // namespace evo
