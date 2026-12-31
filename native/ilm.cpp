// ilm.cpp -- implementation of ilm.hpp (included by api.cpp / selftest.cpp; every function is `inline`).
#include "ilm.hpp"
#include <algorithm>
#include <cmath>
#include <deque>

namespace evo {

inline void ser_tnl(Ser& s, const TNl& N) {
    s.pod(N.nnets); s.pod(N.nc); s.pod(N.nff);
    s.vec(N.type); s.vec(N.in); s.vec(N.out); s.vec(N.fftype); s.vec(N.ffq); s.vec(N.ffd);
    s.vec(N.in_ids); s.vec(N.in_delay); s.vec(N.out_ids); s.vec(N.out_delay); s.vec(N.out_load);
    s.vec(N.in_slew); s.vec(N.net_extra); s.vec(N.alpha);
}
inline void des_tnl(Des& d, TNl& N) {
    d.pod(N.nnets); d.pod(N.nc); d.pod(N.nff);
    d.vec(N.type); d.vec(N.in); d.vec(N.out); d.vec(N.fftype); d.vec(N.ffq); d.vec(N.ffd);
    d.vec(N.in_ids); d.vec(N.in_delay); d.vec(N.out_ids); d.vec(N.out_delay); d.vec(N.out_load);
    d.vec(N.in_slew); d.vec(N.net_extra); d.vec(N.alpha);
}
inline void ser_shell(Ser& s, const IlmShell& S) {
    ser_tnl(s, S.nl); s.vec(S.type); s.vec(S.cell_orig); s.vec(S.pseudo_in_net); s.vec(S.in_port_cap);
    s.pod(S.n_in_ports); s.pod(S.n_out_ports); s.pod(S.period); s.pod(S.unc); s.pod(S.in_slew); s.pod(S.wire_cap);
    s.pod(S.lump_leak_uw); s.pod(S.lump_dyn_uw); s.pod(S.lump_area); s.pod(S.cells_full); s.pod(S.cells_kept); s.pod(S.ffs_full); s.pod(S.ffs_kept);
    if (!S.nl.protected_cells.empty()) s.vec(S.nl.protected_cells);
}
inline bool des_shell(const uint8_t* p, size_t n, IlmShell& S) {
    Des d(p, n); des_tnl(d, S.nl); d.vec(S.type); d.vec(S.cell_orig); d.vec(S.pseudo_in_net); d.vec(S.in_port_cap);
    d.pod(S.n_in_ports); d.pod(S.n_out_ports); d.pod(S.period); d.pod(S.unc); d.pod(S.in_slew); d.pod(S.wire_cap);
    d.pod(S.lump_leak_uw); d.pod(S.lump_dyn_uw); d.pod(S.lump_area); d.pod(S.cells_full); d.pod(S.cells_kept); d.pod(S.ffs_full); d.pod(S.ffs_kept);
    S.nl.protected_cells.clear();
    if (d.ok && d.n < n) d.vec(S.nl.protected_cells);
    return d.ok && d.n == n && (S.nl.protected_cells.empty() || S.nl.protected_cells.size() == (size_t)S.nl.nc);
}
inline size_t shell_bytes(const IlmShell& S) { Ser s; ser_shell(s, S); return s.n; }
inline void ser_top(Ser& s, const TopDesign& T) {
    s.pod(T.n_nets); s.vec(T.inst_module); s.vec(T.inst_off); s.vec(T.pnets); s.vec(T.pi_nets); s.vec(T.pi_arr); s.vec(T.po_nets); s.vec(T.po_out_delay); s.vec(T.po_load);
    std::vector<uint64_t> pk;
    const std::map<uint64_t, std::pair<int, int>> ports(T.ports.begin(), T.ports.end());
    for (auto& kv : ports) { pk.push_back(kv.first); pk.push_back((uint64_t)kv.second.first); pk.push_back((uint64_t)kv.second.second); }
    s.vec(pk);
}
inline bool des_top(const uint8_t* p, size_t n, TopDesign& T) {
    Des d(p, n); d.pod(T.n_nets); d.vec(T.inst_module); d.vec(T.inst_off); d.vec(T.pnets); d.vec(T.pi_nets); d.vec(T.pi_arr); d.vec(T.po_nets); d.vec(T.po_out_delay); d.vec(T.po_load);
    std::vector<uint64_t> pk; d.vec(pk); if (!d.ok) return false;
    T.ports.clear(); for (size_t i = 0; i + 3 <= pk.size(); i += 3) T.ports[pk[i]] = {(int)pk[i + 1], (int)pk[i + 2]};
    return true;
}

// ---------------------------------------------------------------------------------------------------------------- extraction
inline void extract_ilm(const TLib& L, const TNl& N, const std::vector<int>& type, const Sta& S, const std::vector<float>& alpha, double k_dyn, double leak_scale,
                        IlmShell& out, int boundary_inputs, int boundary_outputs) {
    out = IlmShell();
    const int ni = boundary_inputs < 0 ? (int)N.in_ids.size() : boundary_inputs;
    const int no = boundary_outputs < 0 ? (int)N.out_ids.size() : boundary_outputs;
    const int nn = N.nnets, nc = N.nc, nf = N.nff;
    // scratch arrays come from the recycled thread-local arena: no heap allocation per tile after warm-up (the arena is reset by run_tile)
    ScratchArena& AR = tls_arena();
    auto zb = [&](size_t n) { uint8_t* p = AR.array<uint8_t>(n + 1); std::memset(p, 0, n + 1); return p; };
    uint8_t *netfw = zb(nn), *netbw = zb(nn), *fw = zb(nc), *bw = zb(nc), *keptc = zb(nc), *keptf = zb(nf);
    for (int i = 0; i < ni; ++i) netfw[N.in_ids[i]] = 1;
    for (int c : S.topo) { const TCell& tc = L.cells[type[c]]; bool f = false; for (int p = 0; p < tc.nin; p++) if (netfw[N.in[c * 6 + p]]) f = true; if (f) { fw[c] = 1; netfw[N.out[c]] = 1; } }
    for (int i = 0; i < no; ++i) netbw[N.out_ids[i]] = 1;
    for (int i = (int)S.topo.size() - 1; i >= 0; i--) { int c = S.topo[i]; if (netbw[N.out[c]]) { bw[c] = 1; const TCell& tc = L.cells[type[c]]; for (int p = 0; p < tc.nin; p++) netbw[N.in[c * 6 + p]] = 1; } }
    for (int c = 0; c < nc; c++) keptc[c] = fw[c] | bw[c] | (!N.protected_cells.empty() && N.protected_cells[c]);
    for (int f = 0; f < nf; f++) keptf[f] = netfw[N.ffd[f]] | netbw[N.ffq[f]];
    int* ffdrv = AR.array<int>(nn + 1); std::memset(ffdrv, 0xFF, sizeof(int) * (nn + 1)); for (int f = 0; f < nf; f++) ffdrv[N.ffq[f]] = f;
    uint8_t* isport = zb(nn); for (int i = 0; i < ni; ++i) isport[N.in_ids[i]] = 1;
    auto A = [&](int n) { return n < (int)alpha.size() ? alpha[n] : 0.f; };
    auto arrmax = [&](int n) { double a = 0; for (int e = 0; e < 2; e++) if (S.ok[2 * n + e]) a = std::max(a, S.arr[2 * n + e]); return a; };
    auto slwmax = [&](int n) { double a = 0; bool any = false; for (int e = 0; e < 2; e++) if (S.ok[2 * n + e]) { a = std::max(a, S.slew[2 * n + e]); any = true; } return any ? a : S.C.in_slew; };

    TNl& R = out.nl; R.nnets = 2; int* sm = AR.array<int>(nn + 1); std::memset(sm, 0xFF, sizeof(int) * (nn + 1)); sm[0] = 0; sm[1] = 1; R.alpha.assign(2, 0.f);
    auto fresh = [&](int n) { int s = R.nnets++; sm[n] = s; R.alpha.push_back(A(n)); out.pseudo_in_net.push_back(0); return s; };
    out.pseudo_in_net.assign(2, 0);
    struct PI_ { int net; double a, s; }; std::vector<PI_> pseudo_in;
    auto mapnet = [&](int n) {
        if (sm[n] >= 0) return sm[n];
        int s = fresh(n);
        int dc = S.drv[n], df = ffdrv[n];
        bool internal = (dc >= 0 && keptc[dc]) || (df >= 0 && keptf[df]);
        if (!internal && !isport[n]) { pseudo_in.push_back({s, arrmax(n), slwmax(n)}); out.pseudo_in_net[s] = 1; }
        return s;
    };
    out.n_in_ports = ni; out.n_out_ports = no;
    for (int i = 0; i < ni; ++i) { int n = N.in_ids[i], s = mapnet(n); R.in_ids.push_back(s); R.in_delay.push_back(0.0); R.in_slew.push_back(S.C.in_slew); out.in_port_cap.push_back(S.hasl[n] ? S.load[n] : 0.0); }
    for (int c = 0; c < nc; c++) if (keptc[c]) {
        const TCell& tc = L.cells[type[c]]; int base = (int)R.in.size(); R.in.resize(base + 6, 0);
        for (int p = 0; p < tc.nin; p++) R.in[base + p] = mapnet(N.in[c * 6 + p]);
        int o = mapnet(N.out[c]); R.out.push_back(o); R.type.push_back(type[c]); out.cell_orig.push_back(c);
        if (!N.protected_cells.empty()) R.protected_cells.push_back(N.protected_cells[c]);
    }
    for (int f = 0; f < nf; f++) if (keptf[f]) { R.ffq.push_back(mapnet(N.ffq[f])); R.ffd.push_back(mapnet(N.ffd[f])); R.fftype.push_back(N.fftype[f]); }
    for (size_t i = 0; i < N.out_ids.size(); i++) {
        int n = N.out_ids[i];
        if (i >= (size_t)no && (sm[n] < 0 || out.pseudo_in_net[sm[n]])) continue;
        R.out_ids.push_back(mapnet(n)); R.out_delay.push_back(N.out_delay[i]); R.out_load.push_back(N.out_load[i]);
    }
    // dropped sinks: lumped load on the kept drivers' nets
    const double wc = S.C.wire_cap; double* ex = AR.array<double>(nn + 1); std::memset(ex, 0, sizeof(double) * (nn + 1));
    for (int c = 0; c < nc; c++) {
        const TCell& tc = L.cells[type[c]];
        if (keptc[c]) continue;
        out.lump_leak_uw += tc.leak * leak_scale; out.lump_area += tc.area;
        for (int p = 0; p < tc.nin; p++) ex[N.in[c * 6 + p]] += tc.cap[p] + wc;
    }
    for (int f = 0; f < nf; f++) if (!keptf[f]) { const TCell& tc = L.cells[N.fftype[f]]; out.lump_leak_uw += tc.leak * leak_scale; out.lump_area += tc.area; ex[N.ffd[f]] += tc.cap[0] + wc; }
    // lumped dynamic power: every net driven by a dropped cell / flop
    for (int c = 0; c < nc; c++) if (!keptc[c]) { int n = N.out[c]; out.lump_dyn_uw += k_dyn * (double)A(n) * (S.hasl[n] ? S.load[n] : 0.0); }
    for (int f = 0; f < nf; f++) if (!keptf[f]) { int n = N.ffq[f]; out.lump_dyn_uw += k_dyn * (double)A(n) * (S.hasl[n] ? S.load[n] : 0.0); }
    R.net_extra.assign(R.nnets, 0.0);
    for (int n = 2; n < nn; n++) {
        int s = sm[n]; if (s < 0 || out.pseudo_in_net[s]) continue;
        R.net_extra[s] = ex[n] + (N.net_extra.empty() ? 0.0 : N.net_extra[n]);
        if (ex[n] == 0.0) continue;
        double rq = std::min(S.req.empty() ? TINF : S.req[2 * n], S.req.empty() ? TINF : S.req[2 * n + 1]);
        if (rq != TINF) { R.out_ids.push_back(s); R.out_delay.push_back(S.C.period - S.C.unc - rq); R.out_load.push_back(0.0); }
    }
    for (auto& pi : pseudo_in) { R.in_ids.push_back(pi.net); R.in_delay.push_back(pi.a); R.in_slew.push_back(pi.s); }
    R.nc = (int)R.type.size(); R.nff = (int)R.fftype.size(); out.type = R.type;
    out.period = S.C.period; out.unc = S.C.unc; out.in_slew = S.C.in_slew; out.wire_cap = S.C.wire_cap;
    out.cells_full = nc; out.ffs_full = nf; out.cells_kept = R.nc; out.ffs_kept = R.nff;
}

inline PowerRep shell_power(const TLib& L, const IlmShell& S, double k_dyn, double leak_scale) {
    const TNl& N = S.nl; PowerRep r; std::vector<double> load(N.nnets, 0.0);
    for (int c = 0; c < N.nc; c++) { const TCell& tc = L.cells[S.type[c]]; r.leak_uw += tc.leak * leak_scale; for (int p = 0; p < tc.nin; p++) load[N.in[c * 6 + p]] += tc.cap[p] + S.wire_cap; }
    for (int f = 0; f < N.nff; f++) { const TCell& tc = L.cells[N.fftype[f]]; r.leak_uw += tc.leak * leak_scale; load[N.ffd[f]] += tc.cap[0] + S.wire_cap; }
    for (size_t o = 0; o < N.out_ids.size(); o++) load[N.out_ids[o]] += N.out_load[o];
    for (int n = 0; n < N.nnets; n++) load[n] += N.net_extra.empty() ? 0.0 : N.net_extra[n];
    for (int n = 2; n < N.nnets; n++) if (!S.pseudo_in_net[n]) { r.dyn_uw += k_dyn * (double)N.alpha[n] * load[n]; r.cap_pf += load[n]; }
    r.leak_uw += S.lump_leak_uw; r.dyn_uw += S.lump_dyn_uw; r.total_uw = r.dyn_uw + r.leak_uw; return r;
}

// ---------------------------------------------------------------------------------------------------------------- global flow
struct ShellRT { IlmShell sh; Sta S; size_t bytes = 0; };
struct ModAgg { std::vector<double> in_arr, in_slew, out_req, out_load; bool init = false; };
using TimingBudgets = std::map<uint64_t, ModAgg>;

inline void apply_budget(TopDesign& T, const ModAgg& A, const GlobalCfg& cfg) {
    T.pi_arr = A.in_arr; T.pi_slew = A.in_slew; T.po_load = A.out_load;
    for (size_t o = 0; o < A.out_req.size(); ++o)
        T.po_out_delay[o] = A.out_req[o] == TINF ? -1e12 : cfg.period - cfg.unc - A.out_req[o];
}

struct ShellCache {
    const TLib& L; TileStore& store; const GlobalCfg& cfg; std::list<uint64_t> lru; std::unordered_map<uint64_t, std::pair<std::unique_ptr<ShellRT>, std::list<uint64_t>::iterator>> map; size_t total = 0;
    ShellCache(const TLib& l, TileStore& s, const GlobalCfg& c) : L(l), store(s), cfg(c) {}
    ShellRT* get(uint64_t id) {
        auto it = map.find(id);
        if (it != map.end()) { lru.erase(it->second.second); lru.push_front(id); it->second.second = lru.begin(); return it->second.first.get(); }
        TileStore::Reader r; if (!store.map(TK_ILM, id, r)) return nullptr;
        std::unique_ptr<ShellRT> rt(new ShellRT()); bool ok = des_shell(r.data, r.size, rt->sh); store.release(r); if (!ok) return nullptr;
        TCons C; C.period = cfg.period; C.unc = cfg.unc; C.in_slew = cfg.in_slew; C.wire_cap = cfg.wire_cap;
        rt->S.prepare(L, rt->sh.nl, C); rt->bytes = shell_bytes(rt->sh) * 6 + 4096;
        while (total + rt->bytes > cfg.cache_bytes && !lru.empty()) { uint64_t v = lru.back(); lru.pop_back(); total -= map[v].first->bytes; map.erase(v); }
        total += rt->bytes; lru.push_front(id); ShellRT* p = rt.get(); map[id] = {std::move(rt), lru.begin()}; return p;
    }
    void drop(uint64_t id) { auto it = map.find(id); if (it == map.end()) return; lru.erase(it->second.second); total -= it->second.first->bytes; map.erase(it); }
};

inline bool size_boundaries(const TLib& L, TileStore& store, ShellCache& cache, const GlobalCfg& cfg, const TimingBudgets& agg,
                            GlobalResult& R, std::vector<uint64_t>& dirty, std::string* err, const uint64_t* truth = nullptr) {
    for (const auto& kv : agg) {
        ShellRT* rt = cache.get(kv.first); if (!rt) { if (err) *err = "missing ILM to resize"; return false; }
        IlmShell& sh = rt->sh; const ModAgg& A = kv.second;
        for (size_t p = 0; p < A.in_arr.size(); ++p) { sh.nl.in_delay[p] = A.in_arr[p]; sh.nl.in_slew[p] = A.in_slew[p]; }
        for (size_t o = 0; o < A.out_req.size(); ++o) { sh.nl.out_load[o] = A.out_load[o]; sh.nl.out_delay[o] = A.out_req[o] == TINF ? -1e12 : cfg.period - cfg.unc - A.out_req[o]; }
        TCons C{cfg.period, cfg.unc, cfg.in_slew, cfg.wire_cap};
        Sizer Z(L, sh.nl, C, sh.type.data()); Z.lrW = cfg.lr_W; Z.lrEta = cfg.lr_eta;
        if (cfg.w_power != 0.0 && !sh.nl.alpha.empty()) { Z.pw.alpha = sh.nl.alpha.data(); Z.pw.k_dyn = cfg.k_dyn; Z.pw.leak_scale = cfg.leak_scale; Z.pw.w_power = cfg.w_power; }
        if (!Z.S.loop_free) continue;
        Z.run(cfg.period, cfg.size_iters, 5.0, cfg.greedy_polish);
        long ch = 0;
        for (int c = 0; c < sh.nl.nc; ++c) {
            int before = sh.type[c], after = Z.type[c];
            if (before == after) continue;
            if (truth && (L.cells[before].nin != L.cells[after].nin || truth[before] != truth[after])) {
                if (err) *err = "boundary sizing changed a cell function";
                return false;
            }
            ++ch;
        }
        if (!ch) continue;
        sh.type = Z.type; sh.nl.type = Z.type;
        for (int p = 0; p < sh.n_in_ports; ++p) sh.in_port_cap[p] = Z.S.load[sh.nl.in_ids[p]];
        Ser s0; ser_shell(s0, sh); TileStore::Writer w;
        if (!store.begin(TK_ILM, kv.first, s0.n, w)) { if (err) *err = "cannot write resized ILM"; return false; }
        Ser s1; s1.p = w.data; ser_shell(s1, sh);
        if (!store.commit(w)) { if (err) *err = "cannot commit resized ILM"; return false; }
        std::vector<int32_t> patch;
        for (int c = 0; c < sh.nl.nc; ++c) { patch.push_back(sh.cell_orig[c]); patch.push_back(sh.type[c]); }
        if (!store.put(TK_BLOB, kv.first ^ 0x5041544348ull, patch.data(), patch.size() * sizeof(int32_t))) {
            if (err) *err = "cannot commit boundary sizing patch";
            return false;
        }
        R.dirty_cells += ch; R.dirty_modules++; dirty.push_back(kv.first); cache.drop(kv.first);
    }
    return true;
}

inline bool global_sta(const TLib& L, TileStore& store, const TopDesign& T, const GlobalCfg& cfg, GlobalResult& R, std::string* err,
                       TimingBudgets* budgets, ShellCache* shared_cache = nullptr) {
    R = GlobalResult(); const size_t NI = T.inst_module.size();
    ShellCache private_cache(L, store, cfg);
    ShellCache& cache = shared_cache ? *shared_cache : private_cache;
    auto in_out = [&](uint64_t m, int& ni, int& no) { auto it = T.ports.find(m); if (it == T.ports.end()) return false; ni = it->second.first; no = it->second.second; return true; };
    // loads: pin caps of the reader ports + external load
    std::vector<double> topload(T.n_nets, 0.0);
    for (size_t i = 0; i < T.po_nets.size(); i++) topload[T.po_nets[i]] += T.po_load.empty() ? 0.0 : T.po_load[i];
    std::unordered_map<uint64_t, std::vector<double>> pcap;
    for (uint64_t id : T.inst_module) {
        if (pcap.count(id)) continue;
        ShellRT* rt = cache.get(id);
        if (!rt || T.ports.at(id) != std::make_pair(rt->sh.n_in_ports, rt->sh.n_out_ports)) { if (err) *err = "missing ILM or port signature differs"; return false; }
        pcap[id] = rt->sh.in_port_cap;
    }
    for (size_t i = 0; i < NI; i++) { int ni, no; in_out(T.inst_module[i], ni, no); const auto& pc = pcap[T.inst_module[i]]; for (int p = 0; p < ni; p++) topload[T.pnets[T.inst_off[i] + p]] += pc[p]; }
    // topological order (usually the given one)
    std::vector<int> drv(T.n_nets, -1); std::vector<uint32_t> order(NI);
    for (size_t i = 0; i < NI; i++) { int ni, no; in_out(T.inst_module[i], ni, no); for (int p = 0; p < no; p++) drv[T.pnets[T.inst_off[i] + ni + p]] = (int)i; order[i] = (uint32_t)i; }
    bool mono = true;
    for (size_t i = 0; i < NI && mono; i++) { int ni, no; in_out(T.inst_module[i], ni, no); for (int p = 0; p < ni; p++) { int d = drv[T.pnets[T.inst_off[i] + p]]; if (d >= (int)i) { mono = false; break; } } }
    if (!mono) {
        std::vector<int> indeg(NI, 0); std::vector<std::vector<int>> rd(NI);
        for (size_t i = 0; i < NI; i++) { int ni, no; in_out(T.inst_module[i], ni, no); for (int p = 0; p < ni; p++) { int d = drv[T.pnets[T.inst_off[i] + p]]; if (d >= 0) { rd[d].push_back((int)i); indeg[i]++; } } }
        std::deque<int> q; for (size_t i = 0; i < NI; i++) if (!indeg[i]) q.push_back((int)i);
        order.clear(); while (!q.empty()) { int i = q.front(); q.pop_front(); order.push_back(i); for (int j : rd[i]) if (--indeg[j] == 0) q.push_back(j); }
        if (order.size() != NI) { if (err) *err = "combinational loop between instances"; return false; }
    }
    std::vector<double> arr(T.n_nets, 0.0), req(T.n_nets, TINF); std::vector<float> slw(T.n_nets, (float)cfg.in_slew);
    R.table_bytes = (size_t)T.n_nets * 20 + NI * 4;
    TimingBudgets local_budgets;
    TimingBudgets& agg = budgets ? *budgets : local_budgets;
    auto pass = [&](bool collect) -> bool {
        std::fill(arr.begin(), arr.end(), 0.0); std::fill(req.begin(), req.end(), TINF); std::fill(slw.begin(), slw.end(), (float)cfg.in_slew);
        for (size_t i = 0; i < T.pi_nets.size(); i++) {
            arr[T.pi_nets[i]] = T.pi_arr.empty() ? 0.0 : T.pi_arr[i];
            if (!T.pi_slew.empty()) slw[T.pi_nets[i]] = (float)T.pi_slew[i];
        }
        for (size_t i = 0; i < T.po_nets.size(); i++) req[T.po_nets[i]] = std::min(req[T.po_nets[i]], cfg.period - (T.po_out_delay.empty() ? 0.0 : T.po_out_delay[i]) - cfg.unc);
        double wns = TINF, tns = 0; long runs = 0, bcells = 0;
        for (size_t k = 0; k < NI; k++) {                       // forward
            size_t i = order[k]; int ni, no; in_out(T.inst_module[i], ni, no); ShellRT* rt = cache.get(T.inst_module[i]); if (!rt) return false;
            IlmShell& sh = rt->sh;
            for (int p = 0; p < ni; p++) { int net = T.pnets[T.inst_off[i] + p]; sh.nl.in_delay[p] = arr[net]; sh.nl.in_slew[p] = slw[net]; }
            for (int o = 0; o < no; o++) { sh.nl.out_load[o] = topload[T.pnets[T.inst_off[i] + ni + o]]; sh.nl.out_delay[o] = 0.0; }
            rt->S.run(sh.type); runs++; bcells += sh.nl.nc;
            for (int o = 0; o < no; o++) {
                int sn = sh.nl.out_ids[o], tn = T.pnets[T.inst_off[i] + ni + o]; double a = 0, s = cfg.in_slew; bool any = false;
                for (int e = 0; e < 2; e++) if (rt->S.ok[2 * sn + e]) { a = std::max(a, rt->S.arr[2 * sn + e]); s = any ? std::max(s, rt->S.slew[2 * sn + e]) : rt->S.slew[2 * sn + e]; any = true; }
                arr[tn] = a; slw[tn] = (float)s;
            }
        }
        for (size_t k = NI; k-- > 0;) {                         // backward
            size_t i = order[k]; int ni, no; in_out(T.inst_module[i], ni, no); ShellRT* rt = cache.get(T.inst_module[i]); if (!rt) return false;
            IlmShell& sh = rt->sh;
            for (int p = 0; p < ni; p++) { int net = T.pnets[T.inst_off[i] + p]; sh.nl.in_delay[p] = arr[net]; sh.nl.in_slew[p] = slw[net]; }
            for (int o = 0; o < no; o++) { int tn = T.pnets[T.inst_off[i] + ni + o]; sh.nl.out_load[o] = topload[tn]; sh.nl.out_delay[o] = req[tn] == TINF ? -1e12 : cfg.period - cfg.unc - req[tn]; }
            rt->S.run(sh.type); rt->S.backward(sh.type); runs += 2; bcells += sh.nl.nc;
            if (rt->S.wns < wns) { wns = rt->S.wns; R.worst_inst = (int)i; }
            tns += rt->S.tns;
            for (int p = 0; p < ni; p++) { int sn = sh.nl.in_ids[p], tn = T.pnets[T.inst_off[i] + p]; double r = std::min(rt->S.req[2 * sn], rt->S.req[2 * sn + 1]); if (r < req[tn]) req[tn] = r; }
            if (collect) {
                ModAgg& A = agg[T.inst_module[i]];
                if (!A.init) { A.in_arr.assign(ni, 0.0); A.in_slew.assign(ni, 0.0); A.out_req.assign(no, TINF); A.out_load.assign(no, 0.0); A.init = true; }
                for (int p = 0; p < ni; p++) { int tn = T.pnets[T.inst_off[i] + p]; A.in_arr[p] = std::max(A.in_arr[p], arr[tn]); A.in_slew[p] = std::max(A.in_slew[p], (double)slw[tn]); }
                for (int o = 0; o < no; o++) { int tn = T.pnets[T.inst_off[i] + ni + o]; A.out_req[o] = std::min(A.out_req[o], req[tn]); A.out_load[o] = std::max(A.out_load[o], topload[tn]); }
            }
        }
        for (size_t i = 0; i < T.po_nets.size(); i++) if (drv[T.po_nets[i]] < 0) { double sl = cfg.period - (T.po_out_delay.empty() ? 0.0 : T.po_out_delay[i]) - cfg.unc - arr[T.po_nets[i]]; wns = std::min(wns, sl); tns += std::min(0.0, sl); }
        R.wns = wns == TINF ? 0.0 : wns; R.tns = tns; R.min_period = cfg.period - R.wns; R.sta_runs += runs; R.boundary_cells = bcells / 3; R.instances = (long)NI;
        return true;
    };
    if (!pass(cfg.do_size || budgets)) { if (err) *err = "missing ILM record"; return false; }
    R.wns_before_size = R.wns;
    if (cfg.do_size) {
        for (int round = 0; round < 2; round++) {
            std::vector<uint64_t> dirty;
            if (!size_boundaries(L, store, cache, cfg, agg, R, dirty, err)) return false;
            R.size_rounds = round + 1;
            if (dirty.empty()) break;
            agg.clear(); if (!pass(true)) return false;
        }
    }
    return true;
}

inline bool global_sta(const TLib& L, TileStore& store, const TopDesign& T, const GlobalCfg& cfg, GlobalResult& R, std::string* err) {
    return global_sta(L, store, T, cfg, R, err, nullptr);
}

}  // namespace evo
