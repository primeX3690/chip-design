// tile_flow.cpp -- implementation of tile_flow.hpp (included by api.cpp / selftest.cpp; every function is `inline`).
#include "tile_flow.hpp"
#include <pthread.h>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <functional>
#include <mutex>
#include <thread>
#if defined(__GLIBC__)
#  include <malloc.h>
#endif
#include "cover.hpp"
#include "fraig.hpp"
#include "tilegen.hpp"

namespace evo {

inline void default_params(double* P) {
    for (int i = 0; i < P_COUNT; i++) P[i] = 0.0;
    P[P_EFFORT] = 1; P[P_ROUNDS] = 1; P[P_MIN_GAIN] = 0.003; P[P_MAX_CUTS] = 6; P[P_RECOVERY] = 2; P[P_PARETO_K] = 2; P[P_DELAY_SLACK] = 0.05; P[P_MAP_TARGET] = 0;
    P[P_PERIOD] = 10.0; P[P_UNC] = 0.0; P[P_IN_SLEW] = 0.05; P[P_WIRE_CAP] = 0.0015; P[P_SIZE_TARGET] = 0; P[P_SIZE_ITERS] = 12; P[P_AREA_PER_DELAY] = 5.0;
    P[P_LR_W] = 100.0; P[P_LR_ETA] = 6.0; P[P_VDD] = 1.8; P[P_FREQ_MHZ] = 100.0; P[P_LEAK_SCALE] = 1e-3; P[P_W_POWER] = 12.0; P[P_SZ_W_POWER] = 1.0; P[P_CUT_W_DELAY] = 0.0;
    P[P_ACT_WORDS] = 4; P[P_ACT_BETA] = 0.2; P[P_ACT_SETTLE] = 3; P[P_CONFLICT] = 20000; P[P_LEC] = 1; P[P_JOBS] = 1; P[P_MODE] = 0; P[P_TOTAL_ANDS] = 1e6; P[P_TILE_ANDS] = 500000;
    P[P_SEED] = 1; P[P_MAC_W] = 16; P[P_ROWS_PER_STAGE] = 4; P[P_NI] = 128; P[P_NOUT] = 64; P[P_REG_EVERY] = 300; P[P_REGS_RANK] = 192; P[P_FAULT] = 0;
    P[P_RSS_LIMIT_MB] = 1200; P[P_EST_BYTES_PER_AND] = 2300; P[P_GLOBAL_SIZE] = 1; P[P_GLOBAL_CACHE_MB] = 96; P[P_EVICT] = 1; P[P_MAX_TILES] = 0;
}

namespace flow_detail {
struct Tm { std::chrono::steady_clock::time_point t = std::chrono::steady_clock::now(); double lap() { auto n = std::chrono::steady_clock::now(); double d = std::chrono::duration<double>(n - t).count(); t = n; return d; } };

struct BigStack { std::function<void()> f; };
void* big_stack_main(void* p) { ((BigStack*)p)->f(); return nullptr; }
void run_big_stack(std::function<void()> f) {          // the mapper's reference counting recurses deeply on big covers: 512 MiB of VIRTUAL stack
    BigStack b{std::move(f)}; pthread_attr_t attr; pthread_attr_init(&attr); pthread_attr_setstacksize(&attr, (size_t)1 << 29);
    pthread_t th; if (pthread_create(&th, &attr, big_stack_main, &b) == 0) pthread_join(th, nullptr); else b.f();
    pthread_attr_destroy(&attr);
}
inline void return_memory() {
#if defined(__GLIBC__)
    malloc_trim(0);
#endif
}

int recover_tile_drives(const TLib& lib, TNl& nl, const TCons& cons, const Sta& initial, std::vector<int>& types) {
    if (!nl.nc || nl.nc > area_recovery::max_cells || lib.recovery_hold.empty()) return 0;
    std::vector<double> holds;
    for (int type : nl.fftype) holds.push_back(lib.recovery_hold[type]);
    std::vector<double> sink_slew(nl.nnets, TINF);
    std::vector<uint8_t> usable(lib.cells.size()), locked(nl.nc), ports(nl.nnets);
    for (size_t i = 0; i < lib.cells.size(); ++i) {
        const auto& c = lib.cells[i];
        usable[i] = !c.ff && c.area > 0 && c.fam >= 0;
        for (int p = 0; p < c.nin; ++p)
            for (int table : c.arc[p].tab) if (table < 0) usable[i] = 0;
    }
    // Keep the launch and capture loads of the tile's external interface.
    for (int net : nl.in_ids) ports[net] = 1;
    for (int net : nl.out_ids) ports[net] = 1;
    for (int c = 0; c < nl.nc; ++c) {
        locked[c] = ports[nl.out[c]] || (!nl.protected_cells.empty() && nl.protected_cells[c]);
        for (int p = 0; p < lib.cells[types[c]].nin; ++p) locked[c] |= ports[nl.in[6 * c + p]];
    }
    if (initial.wns < 0) return 0;
    return area_recovery::downsize_non_critical_cells(lib, nl, cons,
        {holds.data(), lib.recovery_cap.data(), lib.recovery_slew.data(), sink_slew.data()},
        locked.data(), usable.data(), 0.02 * cons.period, types.data());
}
}  // namespace flow_detail
using namespace flow_detail;

inline bool run_tile(const HierLib& HL, const Aig& spec, const double* P, TileStore& store, CertCache& certs, TileRes& R, uint64_t* id_out,
                     bool greedy_polish) {
    Tm tm, tt0; R = TileRes();
    const TLib& TL = *HL.TL; const MapLib& ML = *HL.ML;
    const double vdd = P[P_VDD], k_dyn = 0.5 * vdd * vdd * P[P_FREQ_MHZ], leak_scale = P[P_LEAK_SCALE], wc = P[P_WIRE_CAP];
    R.ands_spec = spec.num_ands_all();
    { uint8_t h[32]; hash_aig(spec, h); std::memcpy(&R.id, h, 8); }
    if (id_out) *id_out = R.id;
    std::vector<float> alpha; MapResult MR; MappedNl M; std::vector<int> type;
    auto pk = [&](double& slot) { slot = raw_peak_rss_bytes() / 1048576.0; reset_peak_rss(); };
    reset_peak_rss();
    {
        Aig og = P[P_EFFORT] > 0 ? optimize(spec, (int)P[P_EFFORT], (int)P[P_ROUNDS], P[P_MIN_GAIN]) : spec.cleanup();
        og.release_strash(); og.compact(); R.ands_opt = og.num_ands_all(); R.depth = og.depth(); R.t_opt = tm.lap(); pk(R.pk_opt);
        compute_activity(og, (int)P[P_ACT_WORDS], P[P_ACT_BETA], (int)P[P_ACT_SETTLE], 0x5EED0000ull + (uint64_t)P[P_SEED], alpha); R.t_act = tm.lap();
        PowerCtx pw; pw.alpha = alpha.data(); pw.k_dyn = k_dyn; pw.wire_cap = wc; pw.w_power = P[P_W_POWER]; pw.cut_w_delay = P[P_CUT_W_DELAY];
        R.rss_pre_map = current_rss_bytes() / 1048576.0;
        run_big_stack([&]() { MR = map_aig(og, ML, nullptr, true, (int)P[P_MAX_CUTS], (int)P[P_RECOVERY], P[P_DELAY_SLACK], P[P_MAP_TARGET], nullptr, (int)P[P_PARETO_K], &pw); });
        R.t_map = tm.lap(); pk(R.pk_map);
        R.rss_peak_bytes = std::max(R.rss_peak_bytes, current_rss_bytes());
        if (MR.status != 0) { R.status = 1; return false; }
        if (!extract_cover(og, MR, ML, HL.ml2tl, TL, HL.ff_tl, alpha.data(), M)) { R.status = 2; return false; }
        R.t_cover = tm.lap();
    }   // og released here
    { std::vector<Cand>().swap(MR.choice); }
    TNl& nl = M.nl; nl.alpha = M.alpha;
    for (size_t o = 0; o < nl.out_load.size(); o++) nl.out_load[o] = 0.01;
    TCons C; C.period = P[P_PERIOD]; C.unc = P[P_UNC]; C.in_slew = P[P_IN_SLEW]; C.wire_cap = wc;
    {
        Sizer Z(TL, nl, C, nl.type.data()); Z.lrW = P[P_LR_W]; Z.lrEta = P[P_LR_ETA];
        if (P[P_SZ_W_POWER] != 0.0) { Z.pw.alpha = nl.alpha.data(); Z.pw.k_dyn = k_dyn; Z.pw.leak_scale = leak_scale; Z.pw.w_power = P[P_SZ_W_POWER]; }
        if (!Z.S.loop_free) { R.status = 2; return false; }
        double target = P[P_SIZE_TARGET] > 0 ? P[P_SIZE_TARGET] : P[P_PERIOD];
        Z.run(target, (int)P[P_SIZE_ITERS], P[P_AREA_PER_DELAY], greedy_polish);
        type = Z.type; for (int c = 0; c < nl.nc; c++) if (type[c] != nl.type[c]) R.sizing_swaps++;
        nl.type = type; Z.sta(); Z.S.backward(type);
        if (P[P_TRIPLE_WIN] > 0) {
            R.area_recovery_swaps = recover_tile_drives(TL, nl, C, Z.S, type);
            if (R.area_recovery_swaps > 0) { nl.type = Z.type = type; Z.sta(); Z.S.backward(type); }
        }
        R.wns = Z.S.wns; R.min_period = C.period - Z.S.wns; R.area = Z.area();
        R.t_size = tm.lap(); pk(R.pk_size);
        PowerRep pr = power_report(TL, nl, type, nl.alpha.data(), k_dyn, leak_scale, wc); R.dyn_uw = pr.dyn_uw; R.leak_uw = pr.leak_uw;
        R.cells = nl.nc; R.ffs = nl.nff;
        if (P[P_FAULT] > 0 && nl.nc > 0) {          // test hook: break one cell's function (same input count, different truth table) to prove the LEC catches it
            for (int c = 0; c < nl.nc; c++) { const TCell& tc = TL.cells[type[c]]; if (tc.nin < 2) continue; bool done = false;
                for (int j = 0; j < (int)TL.cells.size(); j++) if (!TL.cells[j].ff && TL.cells[j].nin == tc.nin && HL.tt[j] != HL.tt[type[c]]) { type[c] = j; nl.type = type; done = true; break; }
                if (done) break; }
        }
        if (P[P_LEC] > 0) {
            Certificate cert = prove_tile(TL, HL.tt.data(), spec, nl, type, HL.lib_hash, (long)P[P_CONFLICT], certs, &R.lec_hit);
            R.lec = cert.verdict; R.lec_seconds = cert.seconds;
        } else R.lec = 2;
        R.t_lec = tm.lap(); pk(R.pk_lec);
        IlmShell sh; extract_ilm(TL, nl, type, Z.S, nl.alpha, k_dyn, leak_scale, sh);
        R.ilm_cells = sh.cells_kept; R.ilm_ffs = sh.nl.nff; R.ilm_reduction = sh.reduction(); R.t_ilm = tm.lap();
        { PowerRep sp = shell_power(TL, sh, k_dyn, leak_scale); double full = R.dyn_uw + R.leak_uw; R.ilm_power_err = full > 0 ? std::fabs(sp.total_uw - full) / full : 0.0; }
        // ---- serialise straight into the memory-mapped store (zero copy), then evict
        {
            Ser d; ser_tnl(d, nl); d.vec(type); d.pod(R.area); d.pod(R.dyn_uw); d.pod(R.leak_uw); d.pod(R.wns);
            TileStore::Writer w; if (!store.begin(TK_MAPPED, R.id, d.n, w)) { R.status = 2; return false; }
            Ser s; s.p = w.data; ser_tnl(s, nl); s.vec(type); s.pod(R.area); s.pod(R.dyn_uw); s.pod(R.leak_uw); s.pod(R.wns);
            if (!store.commit(w)) { R.status = 2; return false; }
            R.mapped_bytes = d.n;
            Ser e; ser_shell(e, sh); TileStore::Writer w2; if (!store.begin(TK_ILM, R.id, e.n, w2)) { R.status = 2; return false; }
            Ser s2; s2.p = w2.data; ser_shell(s2, sh);
            if (!store.commit(w2)) { R.status = 2; return false; }
            R.shell_bytes = e.n;
        }
        R.t_store = tm.lap();
    }
    tls_arena().reset();
    if (P[P_EVICT] > 0) { tls_arena().trim_pages(); return_memory(); }
    R.t_total = tt0.lap();
    return true;
}

namespace flow_detail2 {

// Net numbering variants: 0 = all primary inputs first, then instance outputs; 1 = allocated on the fly in instance order (a different but equivalent netlist).
TopDesign mk_top(const std::vector<uint64_t>& ids, int ni, int no, int chain_off, int variant) {
    TopDesign T; const size_t K = ids.size(); T.pnets.reserve(K * (size_t)(ni + no)); T.inst_off.resize(K); T.inst_module = ids;
    int nets = 0; std::vector<int32_t> prev_out;
    auto fresh = [&]() { return (int32_t)nets++; };
    // variant 0: PIs first.  count them
    size_t npi = (size_t)ni - (size_t)no * 0;                                      // instance 0 has all ni inputs as PIs ...
    npi = (size_t)ni + (K - 1) * (size_t)(ni - no);                                // ... later instances only their non-chained inputs
    std::vector<std::vector<int32_t>> dummy; (void)dummy;
    std::vector<int32_t> pis; pis.reserve(npi);
    if (variant == 0) { for (size_t i = 0; i < npi; i++) pis.push_back(fresh()); }
    size_t pi_used = 0;
    for (size_t i = 0; i < K; i++) {
        T.inst_off[i] = (uint32_t)T.pnets.size();
        for (int p = 0; p < ni; p++) {
            bool chained = i > 0 && p >= chain_off && p < chain_off + no;
            if (chained) T.pnets.push_back(prev_out[p - chain_off]);
            else { int32_t n = variant == 0 ? pis[pi_used++] : fresh(); if (variant == 1) pis.push_back(n); T.pnets.push_back(n); }
        }
        std::vector<int32_t> outs; for (int o = 0; o < no; o++) { int32_t n = fresh(); outs.push_back(n); T.pnets.push_back(n); }
        prev_out = outs;
    }
    T.n_nets = nets; T.pi_nets = pis; T.pi_arr.assign(pis.size(), 0.0);
    T.po_nets = prev_out; T.po_out_delay.assign(prev_out.size(), 0.0); T.po_load.assign(prev_out.size(), 0.01);
    for (uint64_t id : ids) T.ports[id] = {ni, no};
    return T;
}

struct MemGate {
    std::mutex mu; std::condition_variable cv; size_t avail, total;
    explicit MemGate(size_t t) : avail(t), total(t) {}
    size_t acquire(size_t n) { n = std::min(n, total); std::unique_lock<std::mutex> g(mu); cv.wait(g, [&] { return avail >= n; }); avail -= n; return n; }
    void release(size_t n) { { std::lock_guard<std::mutex> g(mu); avail += n; } cv.notify_all(); }
};

void accumulate(HierResult& R, const TileRes& t, double mult) {
    R.and_nodes += mult * t.ands_spec; R.mapped_cells += mult * (t.cells + t.ffs); R.ffs += mult * t.ffs; R.area += mult * t.area;
    R.dyn_uw += mult * t.dyn_uw; R.leak_uw += mult * t.leak_uw; R.ilm_cells += mult * (t.ilm_cells + t.ilm_ffs); R.full_cells += mult * (t.cells + t.ffs);
    R.t_opt += t.t_opt; R.t_map += t.t_map; R.t_size += t.t_size; R.t_lec += t.t_lec; R.t_ilm += t.t_ilm; R.t_cover += t.t_cover; R.t_act += t.t_act; R.t_store += t.t_store;
    R.tile_wns_min = R.tiles_run == 0 ? t.wns : std::min(R.tile_wns_min, t.wns);
    R.tile_peak_rss_mb = std::max(R.tile_peak_rss_mb, t.rss_peak_bytes / 1048576.0);
}

}  // namespace flow_detail2
using namespace flow_detail2;

// golden vs implementation top level -> stitched ILM global STA + boundary sizing -> boundary miter.  Shared by run_hier and the distributed master.
inline bool finish_common(const HierLib& HL, const double* P, TileStore& store, TopDesign G, TopDesign I0, const std::unordered_map<uint64_t, int>& proved, HierResult& R, std::string* err) {
    Tm tt; const double vdd = P[P_VDD], k_dyn = 0.5 * vdd * vdd * P[P_FREQ_MHZ];
    {   // the implementation top-level goes through the store like an emitted netlist; port counts come from the stored ILM shells
        for (auto& kv : G.ports) { TileStore::Reader r; if (!store.map(TK_ILM, kv.first, r)) { if (err) *err = "missing ILM record"; return false; } IlmShell sh; bool ok = des_shell(r.data, r.size, sh); store.release(r);
            if (!ok) { if (err) *err = "corrupt ILM record"; return false; } I0.ports[kv.first] = {sh.n_in_ports, sh.n_out_ports}; }
        Ser d; ser_top(d, I0); TileStore::Writer w; store.begin(TK_BLOB, 0x544F50ull, d.n, w); Ser s; s.p = w.data; ser_top(s, I0); store.commit(w);
    }
    TopDesign I; { TileStore::Reader r; if (!store.map(TK_BLOB, 0x544F50ull, r) || !des_top(r.data, r.size, I)) { if (err) *err = "cannot read back the stitched top level"; return false; } store.release(r); }
    if (P[P_MISWIRE] > 0 && I.inst_module.size() > 0) {          // test hook: swap two input connections of one instance in the stitched implementation
        size_t k = std::min<size_t>(1, I.inst_module.size() - 1); std::swap(I.pnets[I.inst_off[k]], I.pnets[I.inst_off[k] + 1]);
    }
    GlobalCfg gc; gc.period = P[P_PERIOD]; gc.unc = P[P_UNC]; gc.in_slew = P[P_IN_SLEW]; gc.wire_cap = P[P_WIRE_CAP]; gc.do_size = P[P_GLOBAL_SIZE] > 0; gc.size_iters = (int)P[P_SIZE_ITERS];
    gc.w_power = P[P_SZ_W_POWER]; gc.k_dyn = k_dyn; gc.leak_scale = P[P_LEAK_SCALE]; gc.cache_bytes = (size_t)(P[P_GLOBAL_CACHE_MB] * 1048576.0); gc.lr_W = P[P_LR_W]; gc.lr_eta = P[P_LR_ETA];
    std::string ge; if (!global_sta(*HL.TL, store, I, gc, R.glob, &ge)) { if (err) *err = "global STA: " + ge; return false; }
    R.seconds_global = tt.lap();
    R.miter = boundary_miter(G, I, proved);
    R.seconds_lec_top = tt.lap();
    return true;
}

struct PartSpec { uint64_t id; int ni, no, chain_off; int64_t count; int lec; };

namespace flow_detail3 {
// Partitioned SoC: every partition is one module instantiated `count` times in a chain (instance k+1's inputs [chain_off, chain_off+no) come from instance k's outputs);
// partitions are independent chains.  variant 0: primary inputs numbered first; variant 1: nets numbered on the fly (a different but equivalent netlist).
TopDesign mk_top_parts(const std::vector<PartSpec>& parts, int variant) {
    TopDesign T; size_t K = 0, npi = 0, nin_total = 0; for (auto& p : parts) { K += (size_t)p.count; npi += (size_t)p.ni + (size_t)(p.count - 1) * (size_t)(p.ni - p.no); nin_total += (size_t)p.count * (size_t)(p.ni + p.no); }
    T.inst_module.reserve(K); T.inst_off.reserve(K); T.pnets.reserve(nin_total);
    int32_t nets = 0; auto fresh = [&]() { return nets++; };
    std::vector<int32_t> pis; pis.reserve(npi); size_t pi_used = 0;
    if (variant == 0) for (size_t i = 0; i < npi; i++) pis.push_back(fresh());
    std::vector<int32_t> prev;
    for (auto& p : parts) {
        prev.clear();
        for (long i = 0; i < p.count; i++) {
            T.inst_module.push_back(p.id); T.inst_off.push_back((uint32_t)T.pnets.size());
            for (int q = 0; q < p.ni; q++) {
                bool chained = i > 0 && q >= p.chain_off && q < p.chain_off + p.no;
                if (chained) T.pnets.push_back(prev[q - p.chain_off]);
                else { int32_t n = variant == 0 ? pis[pi_used++] : fresh(); if (variant == 1) pis.push_back(n); T.pnets.push_back(n); }
            }
            prev.assign((size_t)p.no, 0); for (int o = 0; o < p.no; o++) { prev[o] = fresh(); T.pnets.push_back(prev[o]); }
        }
        for (int32_t n : prev) { T.po_nets.push_back(n); }
        T.ports[p.id] = {p.ni, p.no};
    }
    T.n_nets = nets; T.pi_nets = pis; T.pi_arr.assign(pis.size(), 0.0); T.po_out_delay.assign(T.po_nets.size(), 0.0); T.po_load.assign(T.po_nets.size(), 0.01);
    return T;
}
}  // namespace flow_detail3

// Distributed master: all tile records (mapped / ILM / certificate) are already in the store; build the partitioned top, close timing on the ILM shells, run the boundary miter.
inline bool finish_hier(const HierLib& HL, const double* P, const std::string& store_path, const std::vector<PartSpec>& parts, HierResult& R, std::string* err) {
    Tm total; R = HierResult(); R.store_path = store_path;
    TileStore store; std::string e2; if (!store.open_existing(store_path, true, &e2)) { if (err) *err = "cannot open tile store: " + e2; return false; }
    std::unordered_map<uint64_t, int> proved; long inst = 0; R.tile_lec_all = 1;
    for (auto& p : parts) { proved[p.id] = p.lec; inst += p.count; if (p.lec != 1) R.tile_lec_all = 0; }
    R.instances = inst; R.unique_modules = (long)proved.size();
    if (!finish_common(HL, P, store, flow_detail3::mk_top_parts(parts, 0), flow_detail3::mk_top_parts(parts, 1), proved, R, err)) return false;
    R.ilm_reduction = 0; store.close(); R.store_mb = store.bytes() / 1048576.0; R.evictions = (long)store.evictions();
    R.peak_rss_mb = peak_rss_bytes() / 1048576.0; R.seconds = total.lap();
    return true;
}

inline bool run_hier(const HierLib& HL, const double* P, const std::string& store_path, HierResult& R, std::string* err) {
    Tm total; R = HierResult(); R.mode = (int)P[P_MODE]; R.store_path = store_path;
    TileStore store; std::string e2; if (!store.create(store_path, &e2)) { if (err) *err = "cannot create tile store: " + e2; return false; }
    CertCache certs; certs.store = &store;
    const double vdd = P[P_VDD], k_dyn = 0.5 * vdd * vdd * P[P_FREQ_MHZ];
    std::vector<uint64_t> ids; int ni = 0, no = 0, chain_off = 0; std::unordered_map<uint64_t, int> proved;
    std::unordered_map<uint64_t, double> mult;
    Tm tt;
    if (R.mode == 0) {
        int w = (int)P[P_MAC_W]; Aig tile = gen_mac_pipe(w, std::max(1, (int)P[P_ROWS_PER_STAGE]));
        TileRes tr; uint64_t id = 0; if (!run_tile(HL, tile, P, store, certs, tr, &id)) { if (err) *err = "tile flow failed (status " + std::to_string(tr.status) + ")"; return false; }
        long K = std::max<long>(1, (long)(P[P_TOTAL_ANDS] / std::max<long>(1, tr.ands_spec)));
        ni = 4 * w; no = 2 * w; chain_off = 2 * w; ids.assign((size_t)K, id); proved[id] = tr.lec; R.unique_modules = 1; R.tiles_run = 0;
        accumulate(R, tr, (double)K); R.tiles_run = 1; R.jobs_used = 1; R.instances = K; R.note = "Mode A: " + std::to_string(K) + " x pipelined MAC" + std::to_string(w) + " (one unique module, deduplicated)";
        R.tile_lec_all = tr.lec == 1;
    } else {
        long T = (long)std::ceil(P[P_TOTAL_ANDS] / std::max(1.0, P[P_TILE_ANDS])); if (P[P_MAX_TILES] > 0) T = std::min<long>(T, (long)P[P_MAX_TILES]);
        T = std::max<long>(1, T); ni = (int)P[P_NI]; no = (int)P[P_NOUT]; chain_off = 0;
        if (no > ni) { if (err) *err = "P_NOUT must be <= P_NI"; return false; }
        ids.assign((size_t)T, 0); std::vector<TileRes> trs((size_t)T); std::atomic<long> next(0); std::atomic<int> failed(0);
        size_t need = (size_t)(P[P_EST_BYTES_PER_AND] * P[P_TILE_ANDS]);
        size_t base = current_rss_bytes(), lim = (size_t)(P[P_RSS_LIMIT_MB] * 1048576.0), reserve = (size_t)96 << 20;
        size_t budget = lim > base + reserve ? lim - base - reserve : need;
        budget = std::max(budget, need);
        int jobs = std::max(1, std::min((int)P[P_JOBS], (int)std::max<size_t>(1, budget / std::max<size_t>(1, need)))); R.jobs_used = jobs;
        MemGate gate(budget);
        auto worker = [&]() {
            for (;;) {
                long t = next++; if (t >= T) break;
                Aig spec = gen_irregular((uint64_t)P[P_SEED] * 1000003ull + (uint64_t)t * 7919ull + 17, (int)P[P_TILE_ANDS], ni, no, (int)P[P_REG_EVERY], (int)P[P_REGS_RANK]);
                size_t got = gate.acquire(need);
                uint64_t id = 0; bool ok = run_tile(HL, spec, P, store, certs, trs[t], &id); ids[t] = id; if (!ok) failed++;
                gate.release(got);
            }
        };
        std::vector<std::thread> th; for (int j = 0; j < jobs; j++) th.emplace_back(worker); for (auto& x : th) x.join();
        if (failed) { if (err) *err = std::to_string(failed.load()) + " tile(s) failed"; return false; }
        std::unordered_map<uint64_t, int> seen;
        for (long t = 0; t < T; t++) { accumulate(R, trs[t], 1.0); R.tiles_run++; seen[ids[t]]++; proved[ids[t]] = trs[t].lec; if (trs[t].lec != 1) R.tile_lec_all = 0; }
        R.unique_modules = (long)seen.size(); R.instances = T;
        R.note = "Mode B: " + std::to_string(T) + " distinct irregular tiles, dedup bypassed (" + std::to_string(seen.size()) + " unique)";
    }
    R.seconds_tiles = tt.lap();
    R.cert_hits = certs.hits; R.cert_misses = certs.misses;
    if (!finish_common(HL, P, store, mk_top(ids, ni, no, chain_off, 0), mk_top(ids, ni, no, chain_off, 1), proved, R, err)) return false;
    R.ilm_reduction = R.full_cells > 0 ? 100.0 * (1.0 - R.ilm_cells / R.full_cells) : 0.0;
    store.close();
    R.store_mb = store.bytes() / 1048576.0; R.evictions = (long)store.evictions(); R.arena_grows = (long)tls_arena().grows;
    R.peak_rss_mb = peak_rss_bytes() / 1048576.0; R.seconds = total.lap();
    return true;
}

inline std::string hier_json(const HierResult& R) {
    char b[4096];
    std::snprintf(b, sizeof b,
        "{\"mode\":%d,\"note\":\"%s\",\"instances\":%ld,\"unique_modules\":%ld,\"tiles_run\":%ld,\"and_nodes\":%.0f,\"mapped_cells\":%.0f,\"flops\":%.0f,"
        "\"area_um2\":%.1f,\"dyn_mw\":%.6f,\"leak_mw\":%.6f,\"power_mw\":%.6f,\"tile_wns_ns\":%.6f,\"global_wns_ns\":%.6f,\"global_wns_before_sizing_ns\":%.6f,\"min_period_ns\":%.6f,"
        "\"max_freq_mhz\":%.3f,\"global_tns_ns\":%.6f,\"boundary_cells_walked\":%ld,\"global_sta_runs\":%ld,\"dirty_modules\":%ld,\"dirty_cells\":%ld,\"size_rounds\":%d,"
        "\"ilm_reduction_pct\":%.3f,\"ilm_cells\":%.0f,\"tile_lec_all\":%d,\"cert_hits\":%ld,\"cert_misses\":%ld,\"miter_verdict\":%d,\"miter_pairs\":%ld,\"miter_mismatches\":%ld,"
        "\"miter_cut_vars\":%ld,\"miter_detail\":\"%s\",\"peak_rss_mb\":%.1f,\"tile_peak_rss_mb\":%.1f,\"seconds\":%.2f,\"seconds_tiles\":%.2f,\"seconds_global\":%.2f,\"seconds_lec_top\":%.2f,"
        "\"jobs_used\":%d,\"store_mb\":%.1f,\"evictions\":%ld,\"arena_grows\":%ld,\"stage_s\":{\"optimise\":%.2f,\"activity\":%.2f,\"map\":%.2f,\"cover\":%.2f,\"size\":%.2f,\"tile_lec\":%.2f,\"ilm\":%.2f,\"store\":%.2f},"
        "\"simd\":\"%s\"}",
        R.mode, R.note.c_str(), R.instances, R.unique_modules, R.tiles_run, R.and_nodes, R.mapped_cells, R.ffs, R.area, R.dyn_uw / 1000.0, R.leak_uw / 1000.0, (R.dyn_uw + R.leak_uw) / 1000.0,
        R.tile_wns_min, R.glob.wns, R.glob.wns_before_size, R.glob.min_period, R.glob.min_period > 0 ? 1000.0 / R.glob.min_period : 0.0, R.glob.tns, R.glob.boundary_cells, R.glob.sta_runs,
        R.glob.dirty_modules, R.glob.dirty_cells, R.glob.size_rounds, R.ilm_reduction, R.ilm_cells, R.tile_lec_all, R.cert_hits, R.cert_misses, R.miter.verdict, R.miter.pairs, R.miter.mismatches,
        R.miter.cut_vars, R.miter.detail.c_str(), R.peak_rss_mb, R.tile_peak_rss_mb, R.seconds, R.seconds_tiles, R.seconds_global, R.seconds_lec_top, R.jobs_used, R.store_mb, R.evictions,
        R.arena_grows, R.t_opt, R.t_act, R.t_map, R.t_cover, R.t_size, R.t_lec, R.t_ilm, R.t_store, simd::name());
    return b;
}

}  // namespace evo
