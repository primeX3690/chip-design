// api.cpp -- C ABI of the EvoHDL native kernel (loaded from Python with ctypes).
#include <pthread.h>
#include <cstdint>
#include <cstring>
#include "aig.hpp"
#include "opt.hpp"
#include "fraig.hpp"
#include "map.hpp"
#include "netlist.hpp"
#include "partition.hpp"
#include "sta.hpp"
#include "choice.hpp"
#include "odc.hpp"
#include "bridge.hpp"
#include "power.hpp"
#include "simd.hpp"
#include "tile_store.cpp"
#include "ilm.cpp"
#include "hlec.cpp"
#include "area_recovery.cpp"
#include "tile_flow.cpp"
#include "tilegen.hpp"
#include "macro.hpp"
#include "macro_flow.hpp"
#include "region_flow.hpp"
#include "clock_gating.cpp"
#include "mbff.cpp"
#include "multi_vt.cpp"
#include "phys_aware.cpp"
#include "sta.cpp"
#include "cryo_lib.cpp"
#include "cryo_opt.cpp"
#include "multiphysics_signoff.cpp"
#include "retiming.cpp"
#include "dft_scan.cpp"
#include "tmr_radhard.cpp"
#include "logic_locking.cpp"
#include "safe_fsm.cpp"
#include "sca_shield.cpp"
#include "set_filter.cpp"

using namespace evo;

extern "C" {

int evo_version() { return 1; }

void* evo_aig_import(int n, const uint8_t* kind, const int* f0, const int* f1, int ni, const int* in_vars, int nl,
                     const int* latch_vars, const int* latch_init, const int* latch_next, int nout, const int* outs) {
    Aig* g = new Aig();
    std::vector<int> m(n, 0);
    for (int i = 0; i < ni; i++) m[in_vars[i]] = g->new_input();
    for (int j = 0; j < nl; j++) m[latch_vars[j]] = g->new_latch(latch_init[j]);
    std::vector<uint8_t> reach(n, 0);
    std::vector<int> st;
    for (int i = 0; i < nout; i++) st.push_back(outs[i] >> 1);
    for (int j = 0; j < nl; j++) if (latch_next[j] >= 0) st.push_back(latch_next[j] >> 1);
    while (!st.empty()) {
        int v = st.back(); st.pop_back();
        if (v == 0 || reach[v]) continue;
        reach[v] = 1;
        if (kind[v] == 3) { st.push_back(f0[v] >> 1); st.push_back(f1[v] >> 1); }
    }
    for (int v = 1; v < n; v++)
        if (reach[v] && kind[v] == 3) m[v] = g->AND(m[f0[v] >> 1] ^ (f0[v] & 1), m[f1[v] >> 1] ^ (f1[v] & 1));
    for (int i = 0; i < nout; i++) g->outs.push_back(m[outs[i] >> 1] ^ (outs[i] & 1));
    for (int j = 0; j < nl; j++) g->nexts[j] = latch_next[j] >= 0 ? (m[latch_next[j] >> 1] ^ (latch_next[j] & 1)) : -1;
    g->compact();
    return g;
}
void evo_aig_free(void* h) { delete (Aig*)h; }
// info: [size, ni, nl, nands, nout, depth]
void evo_aig_info(void* h, int* out) {
    Aig* g = (Aig*)h;
    out[0] = g->size(); out[1] = g->ni; out[2] = g->nl; out[3] = g->num_ands_all(); out[4] = (int)g->outs.size(); out[5] = g->depth();
}
void evo_aig_export(void* h, uint8_t* kind, int* f0, int* f1, int* outs, int* nexts, int* latch_init) {
    Aig* g = (Aig*)h;
    for (int v = 0; v < g->size(); v++) { kind[v] = g->kd(v); bool a = g->is_and(v); f0[v] = a ? g->f0[v] : 0; f1[v] = a ? g->f1[v] : 0; }
    for (size_t i = 0; i < g->outs.size(); i++) outs[i] = g->outs[i];
    for (int j = 0; j < g->nl; j++) { nexts[j] = g->nexts[j]; latch_init[j] = g->latch_init[j]; }
}
// bytes held by the packed node storage + strash table, and node count
long evo_aig_mem(void* h, long* nodes) { Aig* g = (Aig*)h; *nodes = g->size(); return (long)g->mem_bytes(); }
void* evo_optimize(void* h, int effort, int rounds, double min_gain) { return new Aig(optimize(*(Aig*)h, effort, rounds, min_gain)); }
void* evo_balance(void* h) { return new Aig(balance(*(Aig*)h)); }
void* evo_rewrite(void* h, int k, int max_cuts, int shannon, int zero_gain) { return new Aig(rewrite(*(Aig*)h, k, max_cuts, shannon != 0, zero_gain != 0)); }
void* evo_resub(void* h) { return new Aig(resub(*(Aig*)h)); }
void* evo_fraig(void* h) { return new Aig(fraig(*(Aig*)h)); }
// stats: [windows, replaced, nodes saved]
void* evo_odc(void* h, long* stats) { OdcStats s; Aig* r = new Aig(odc_prune(*(Aig*)h, &s)); stats[0] = s.windows; stats[1] = s.replaced; stats[2] = s.saved; return r; }
void* evo_cleanup(void* h) { return new Aig(((Aig*)h)->cleanup()); }

void* evo_maplib_new(int ncell, const double* area, const double* delay, int inv, int k, int ngroups, const int* g_n,
                     const uint64_t* g_f, const int* g_npicks, const int* g_picks) {
    MapLib* L = new MapLib();
    L->area.assign(area, area + ncell); L->delay.assign(delay, delay + ncell); L->inv = inv; L->k = k;
    int pos = 0;
    for (int i = 0; i < ngroups; i++) {
        MapGroup g; g.n = g_n[i]; g.f = g_f[i];
        for (int j = 0; j < g_npicks[i]; j++) g.picks.push_back(g_picks[pos++]);
        L->groups.push_back(g);
    }
    L->build();
    return L;
}
int evo_maplib_has2(void* h) { return ((MapLib*)h)->has2 ? 1 : 0; }
void evo_maplib_free(void* h) { delete (MapLib*)h; }

struct MapJob { const Aig* g; const MapLib* L; const double* area; int delay_obj, max_cuts, recovery; MapResult* R; double slack = 0.0, target = 0.0; const ChoiceMembers* ch = nullptr; int pareto_k = 0; const PowerCtx* pw = nullptr; };
static void* map_thread(void* p) {
    MapJob* j = (MapJob*)p;
    *j->R = map_aig(*j->g, *j->L, j->area, j->delay_obj != 0, j->max_cuts, j->recovery, j->slack, j->target, j->ch, j->pareto_k, j->pw);
    return nullptr;
}
void* evo_map(void* lib, void* aig, const double* area_override, int delay_obj, int max_cuts, int recovery) {
    MapResult* R = new MapResult();
    MapJob job{(const Aig*)aig, (const MapLib*)lib, area_override, delay_obj, max_cuts, recovery, R};
    pthread_attr_t attr; pthread_attr_init(&attr);
    pthread_attr_setstacksize(&attr, (size_t)1 << 29);     // 512 MiB virtual: deep reference-count recursion on big covers
    pthread_t th;
    if (pthread_create(&th, &attr, map_thread, &job) == 0) pthread_join(th, nullptr);
    else map_thread(&job);
    pthread_attr_destroy(&attr);
    return R;
}
void* evo_map_ex(void* lib, void* aig, const double* area_override, int delay_obj, int max_cuts, int recovery, double slack, double target, int pareto_k) {
    MapResult* R = new MapResult();
    MapJob job{(const Aig*)aig, (const MapLib*)lib, area_override, delay_obj, max_cuts, recovery, R, slack, target, nullptr, pareto_k};
    pthread_attr_t attr; pthread_attr_init(&attr);
    pthread_attr_setstacksize(&attr, (size_t)1 << 29);
    pthread_t th;
    if (pthread_create(&th, &attr, map_thread, &job) == 0) pthread_join(th, nullptr);
    else map_thread(&job);
    pthread_attr_destroy(&attr);
    return R;
}
void evo_map_delays(void* h, double* out) { MapResult* R = (MapResult*)h; out[0] = R->dmin; out[1] = R->dreq; }
int evo_map_status(void* h, int* bad) { MapResult* R = (MapResult*)h; *bad = R->bad_node; return R->status; }
void evo_map_export(void* h, int8_t* kind, int8_t* nf, int* cell, int* fin) {
    MapResult* R = (MapResult*)h;
    for (size_t k = 0; k < R->choice.size(); k++) {
        const Cand& c = R->choice[k];
        kind[k] = c.kind; nf[k] = c.nf; cell[k] = c.cell;
        for (int i = 0; i < 6; i++) fin[k * 6 + i] = c.fin[i];
    }
}
void evo_map_free(void* h) { delete (MapResult*)h; }

// returns 1 equivalent, 0 not equivalent (cex filled: ni+nl ints), 2 unknown; stats[2] = {sweep checks, miter sat calls}
int evo_cec(void* a, void* b, long conflict_limit, int* cex, long* stats) {
    std::vector<int> c;
    int r = cec(*(Aig*)a, *(Aig*)b, conflict_limit, c, stats);
    if (r == 0) for (size_t i = 0; i < c.size(); i++) cex[i] = c[i];
    return r;
}

static FlatNl mk_flat(int nnets, int ncells, const uint64_t* tt, const int* m, const int* in, const int* out, int nin, const int* in_ids,
                      int nff, const int* ff_q, const int* ff_d, int nout, const int* out_ids) {
    FlatNl f; f.nnets = nnets; f.ncells = ncells; f.tt = tt; f.m = m; f.in = in; f.out = out; f.nin = nin; f.in_ids = in_ids;
    f.nff = nff; f.ff_q = ff_q; f.ff_d = ff_d; f.nout = nout; f.out_ids = out_ids;
    return f;
}
void* evo_nl_to_aig(int nnets, int ncells, const uint64_t* tt, const int* m, const int* in, const int* out, int nin, const int* in_ids,
                    int nff, const int* ff_q, const int* ff_d, int nout, const int* out_ids) {
    FlatNl f = mk_flat(nnets, ncells, tt, m, in, out, nin, in_ids, nff, ff_q, ff_d, nout, out_ids);
    Aig* g = new Aig();
    if (!nl_to_aig(f, *g)) { delete g; return nullptr; }
    return g;
}
int evo_nl_toggles(int nnets, int ncells, const uint64_t* tt, const int* m, const int* in, const int* out, int nin, const int* in_ids,
                   int nff, const int* ff_q, const int* ff_d, int nout, const int* out_ids, int cycles, int nbits, const uint64_t* vecs, int64_t* toggles) {
    FlatNl f = mk_flat(nnets, ncells, tt, m, in, out, nin, in_ids, nff, ff_q, ff_d, nout, out_ids);
    return nl_toggles(f, cycles, nbits, vecs, toggles) ? 0 : 1;
}

// k-way FM partition of the AND nodes. part_out has one int per AND node in ascending var order; returns cut hyperedges,
// stats[0]=cut before refinement (topological split), stats[1]=hyperedges, stats[2]=vertices
long evo_partition(void* h, int k, double balance, int passes, int* part_out, long* stats) {
    Aig* g = (Aig*)h;
    std::vector<int> vid, vars; Hyper hy = aig_hypergraph(*g, vid, vars);
    std::vector<int> base(hy.n);
    for (int i = 0; i < hy.n; i++) base[i] = (int)((long)i * k / std::max(1, hy.n));
    stats[0] = cut_size(hy, base); stats[1] = hy.m(); stats[2] = hy.n;
    std::vector<int> part; long cut = partition_kway(hy, k, balance, passes, part);
    for (int i = 0; i < hy.n; i++) part_out[i] = part[i];
    return cut;
}


// multilevel acyclic partition. stats: [contiguous-split cut, nets, vertices, levels]
long evo_partition_ml(void* h, int k, double balance, int passes, int* part_out, long* stats) {
    Aig* g = (Aig*)h;
    std::vector<int> vid, vars; Hyper hy = aig_hypergraph(*g, vid, vars);
    std::vector<int> base(hy.n);
    for (int i = 0; i < hy.n; i++) base[i] = (int)((long)i * k / std::max(1, hy.n));
    stats[0] = cut_size(hy, base); stats[1] = hy.m(); stats[2] = hy.n;
    std::vector<int> part; long lv = 0; long cut = partition_multilevel(hy, k, balance, passes, part, &lv);
    stats[3] = lv;
    for (int i = 0; i < hy.n; i++) part_out[i] = part[i];
    return cut;
}

// ------------------------------------------------------------------------------------------------ choice networks
// 1:1 import (no cleanup, no re-strashing of nodes: dangling choice members keep their node ids). Combinational graphs only.
void* evo_aig_import_exact(int n, const uint8_t* kind, const int* f0, const int* f1, int ni, int nout, const int* outs) {
    Aig* g = new Aig();
    g->reserve((size_t)n + 4);
    for (int i = 0; i < ni; i++) g->new_input();
    int ands = 0;
    for (int v = 1 + ni; v < n; v++) {
        int a = f0[v], b = f1[v]; if (a > b) std::swap(a, b);
        g->f0.push_back(a); g->f1.push_back(b); ands++;
    }
    g->tcount = ands;
    g->rehash(std::max<size_t>(1021, (size_t)ands * 10 / 7 + 1));
    for (int i = 0; i < nout; i++) g->outs.push_back(outs[i]);
    return g;
}
// stats: [sat_calls, merged, unknown, members, nodes_in]
void* evo_choice_build(int nvar, void** vars, const uint64_t* pats, int max_members, long conflict_limit, int max_cone, long* stats) {
    ChoiceNet* c = new ChoiceNet();
    std::vector<const Aig*> vs; for (int i = 0; i < nvar; i++) vs.push_back((const Aig*)vars[i]);
    build_choice(vs, pats, max_members, conflict_limit, max_cone, *c);
    stats[0] = c->st.sat_calls; stats[1] = c->st.merged; stats[2] = c->st.unknown; stats[3] = c->st.members; stats[4] = c->st.nodes_in;
    return c;
}
long evo_choice_nmembers(void* h) { return (long)((ChoiceNet*)h)->mrep.size(); }
void evo_choice_members(void* h, int* rep, int* mem, int* ph) {
    ChoiceNet* c = (ChoiceNet*)h;
    for (size_t i = 0; i < c->mrep.size(); i++) { rep[i] = c->mrep[i]; mem[i] = c->mmem[i]; ph[i] = c->mph[i]; }
}
void* evo_choice_graph(void* h) { ChoiceNet* c = (ChoiceNet*)h; Aig* g = new Aig(std::move(c->g)); g->compact(); return g; }
void evo_choice_free(void* h) { delete (ChoiceNet*)h; }

// class-aware mapping. members given as triples (rep, member, phase) in insertion order.
void* evo_map_choice(void* lib, void* aig, const double* area_override, int delay_obj, int max_cuts, int recovery, double slack, double target,
                     int nmem, const int* mrep, const int* mmem, const int* mph, int pareto_k) {
    MapResult* R = new MapResult();
    const Aig* g = (const Aig*)aig;
    ChoiceMembers cm = choice_csr(g->size(), mrep, mmem, mph, nmem);
    MapJob job{g, (const MapLib*)lib, area_override, delay_obj, max_cuts, recovery, R, slack, target, &cm, pareto_k};
    pthread_attr_t attr; pthread_attr_init(&attr);
    pthread_attr_setstacksize(&attr, (size_t)1 << 29);
    pthread_t th;
    if (pthread_create(&th, &attr, map_thread, &job) == 0) pthread_join(th, nullptr);
    else map_thread(&job);
    pthread_attr_destroy(&attr);
    return R;
}

// ------------------------------------------------------------------------------------------------ hierarchy / streaming bridge
// stamp template `t` into `dst`; in_lits: t.ni destination literals; out_lits: t.outs.size() results; range: [first new var, size after]
void evo_aig_stamp(void* dst, void* t, const int* in_lits, int* out_lits, int* range) { stamp_template(*(Aig*)dst, *(Aig*)t, in_lits, out_lits, range); }
void* evo_aig_new_arena(int ni, long reserve) { Aig* g = new Aig(); g->reserve((size_t)reserve); for (int i = 0; i < ni; i++) g->new_input(); return g; }
int evo_aig_and(void* h, int a, int b) { return ((Aig*)h)->AND(a, b); }
void evo_aig_add_output(void* h, int lit) { ((Aig*)h)->outs.push_back(lit); }
void* evo_gen_csa(int n, int r0, int r1, int kind) { Aig* g = new Aig(gen_csa_block(n, r0, r1, kind)); g->compact(); return g; }
void evo_aig_sig(void* h, uint64_t* out) { aig_signature(*(Aig*)h, out); }

// ------------------------------------------------------------------------------------------------ STA / sizing
void* evo_tlib_new(int ntab, const int* tn1, const int* tn2, const double* x1, const double* x2, const double* v,
                   int ncell, const double* area, const double* leak, const int8_t* ff, const int* nin, const double* cap,
                   const int8_t* arc_ok, const int8_t* arc_sense, const int* arc_tab, const int8_t* clkq_ok, const int8_t* clkq_sense,
                   const int* clkq_tab, const int* su, const int* fam_id, int nfam, const int* fam_start, const int* fam_members) {
    TLib* L = new TLib();
    size_t o1 = 0, o2 = 0, ov = 0;
    L->tabs.resize(ntab);
    for (int i = 0; i < ntab; i++) {
        TTable& t = L->tabs[i]; t.n1 = tn1[i]; t.n2 = tn2[i];
        t.x1.assign(x1 + o1, x1 + o1 + t.n1); t.x2.assign(x2 + o2, x2 + o2 + t.n2); t.v.assign(v + ov, v + ov + (size_t)t.n1 * t.n2);
        o1 += t.n1; o2 += t.n2; ov += (size_t)t.n1 * t.n2;
    }
    L->cells.resize(ncell);
    for (int i = 0; i < ncell; i++) {
        TCell& c = L->cells[i]; c.area = area[i]; c.leak = leak[i]; c.ff = ff[i] != 0; c.nin = nin[i]; c.fam = fam_id[i];
        for (int p = 0; p < 6; p++) {
            c.cap[p] = cap[i * 6 + p]; c.arc[p].ok = arc_ok[i * 6 + p] != 0; c.arc[p].sense = arc_sense[i * 6 + p];
            for (int k = 0; k < 4; k++) c.arc[p].tab[k] = arc_tab[(i * 6 + p) * 4 + k];
        }
        c.clkq.ok = clkq_ok[i] != 0; c.clkq.sense = clkq_sense[i]; for (int k = 0; k < 4; k++) c.clkq.tab[k] = clkq_tab[i * 4 + k];
        c.su[0] = su[i * 2]; c.su[1] = su[i * 2 + 1];
    }
    L->fam.resize(nfam);
    for (int f = 0; f < nfam; f++) L->fam[f].assign(fam_members + fam_start[f], fam_members + fam_start[f + 1]);
    return L;
}
void evo_tlib_free(void* h) { delete (TLib*)h; }

void* evo_tnl_new(int nnets, int nc, const int* type, const int* in, const int* out, int nff, const int* fftype, const int* ffq, const int* ffd,
                  int nin, const int* in_ids, const double* in_delay, int nout, const int* out_ids, const double* out_delay, const double* out_load) {
    TNl* N = new TNl(); N->nnets = nnets; N->nc = nc; N->nff = nff;
    N->type.assign(type, type + nc); N->in.assign(in, in + (size_t)nc * 6); N->out.assign(out, out + nc);
    N->fftype.assign(fftype, fftype + nff); N->ffq.assign(ffq, ffq + nff); N->ffd.assign(ffd, ffd + nff);
    N->in_ids.assign(in_ids, in_ids + nin); N->in_delay.assign(in_delay, in_delay + nin);
    N->out_ids.assign(out_ids, out_ids + nout); N->out_delay.assign(out_delay, out_delay + nout); N->out_load.assign(out_load, out_load + nout);
    return N;
}
void evo_tnl_free(void* h) { delete (TNl*)h; }

int evo_region_put_ilm(void* store, void* lib, void* netlist, uint64_t id, int ni, int no,
                       const uint8_t* protection, double period, double in_slew, double wire_cap, int* counts) {
    auto& st = *static_cast<TileStore*>(store);
    auto& N = *static_cast<TNl*>(netlist);
    const auto& L = *static_cast<TLib*>(lib);
    if (ni < 1 || no < 1 || ni > (int)N.in_ids.size() || no > (int)N.out_ids.size()) return 1;
    if (protection && N.nc) N.protected_cells.assign(protection, protection + N.nc);
    Sta sta;
    sta.prepare(L, N, {period, 0, in_slew, wire_cap});
    if (!sta.loop_free) return 2;
    sta.run(N.type); sta.backward(N.type);
    IlmShell shell;
    auto& arena = tls_arena();
    auto mark = arena.mark();
    extract_ilm(L, N, N.type, sta, N.alpha, 0, 1e-3, shell, ni, no);
    arena.release_to(mark); arena.trim_pages();
    TileStore::Writer writer;
    if (!st.begin(TK_ILM, id, shell_bytes(shell), writer)) return 3;
    Ser payload; payload.p = writer.data; ser_shell(payload, shell);
    counts[0] = shell.nl.nc; counts[1] = shell.nl.nff;
    counts[2] = std::count(shell.nl.protected_cells.begin(), shell.nl.protected_cells.end(), 1);
    return st.commit(writer) ? 0 : 3;
}

// res: [wns, tns, min_period, n_endpoints, loop_free]; ep_slack (optional, n_endpoints doubles): outputs first, then flops
int evo_sta(void* lib, void* nl, const int* type, double period, double unc, double in_slew, double wire_cap, double* res, double* ep_slack) {
    TNl* N = (TNl*)nl; TCons C; C.period = period; C.unc = unc; C.in_slew = in_slew; C.wire_cap = wire_cap;
    Sta S; S.prepare(*(TLib*)lib, *N, C);
    if (!S.loop_free) { res[4] = 0; return 1; }
    std::vector<int> t(type, type + N->nc);
    S.run(t);
    res[0] = S.wns; res[1] = S.tns; res[2] = S.min_period; res[3] = (double)S.ep_slack.size(); res[4] = 1;
    if (ep_slack) for (size_t i = 0; i < S.ep_slack.size(); i++) ep_slack[i] = S.ep_slack[i];
    return 0;
}
// mode 0: Lagrangian relaxation (+ exact greedy polish + slack downsizing); mode 1: exact greedy only.
// info: [p_before, p_after, area_before, area_after, wns_after, swaps, iters, sta_runs, met]
int evo_size(void* lib, void* nl, int* type_inout, double period, double unc, double in_slew, double wire_cap, double target, int iters,
             double area_per_delay, int mode, int polish, double* info) {
    TNl* N = (TNl*)nl; TCons C; C.period = period; C.unc = unc; C.in_slew = in_slew; C.wire_cap = wire_cap;
    Sizer Z(*(TLib*)lib, *N, C, type_inout);
    if (!Z.S.loop_free) return 1;
    if (mode == 1) {
        Z.info.area_before = Z.area(); Z.sta(); Z.info.p_before = Z.S.min_period;
        Z.greedy(target, 200, 6, 1e-4);
        Z.info.p_after = Z.S.min_period; Z.info.area_after = Z.area(); Z.info.wns_after = Z.S.wns; Z.info.met = target > 0 ? Z.S.min_period <= target : 1;
    } else Z.run(target, iters, area_per_delay, polish);
    int sw = 0; for (int i = 0; i < N->nc; i++) { if (Z.type[i] != type_inout[i]) sw++; type_inout[i] = Z.type[i]; }
    info[0] = Z.info.p_before; info[1] = Z.info.p_after; info[2] = Z.info.area_before; info[3] = Z.info.area_after; info[4] = Z.info.wns_after;
    info[5] = sw; info[6] = Z.info.iters; info[7] = Z.info.sta_runs; info[8] = Z.info.met;
    return 0;
}


// ------------------------------------------------------------------------------------------------ v12: power, SIMD, tiles, hierarchy
int evo_simd_avx2() { return simd::enabled ? 1 : 0; }
// power data of the map library: 6 pin capacitances (pF) and leakage (uW) per map-lib cell
void evo_maplib_set_power(void* h, int ncell, const double* pcap6, const double* leak_uw) {
    MapLib* L = (MapLib*)h; L->pcap6.assign(pcap6, pcap6 + (size_t)ncell * 6); L->leak_uw.assign(leak_uw, leak_uw + ncell);
}

void evo_maplib_enable_power_priority(void* h) { ((MapLib*)h)->power_priority = true; }
// Monte-Carlo toggle rates of every AIG var (nwords*64 samples, input toggle probability beta)
void evo_aig_activity(void* h, int nwords, double beta, int settle, uint64_t seed, float* out) {
    std::vector<float> a; compute_activity(*(Aig*)h, nwords, beta, settle, seed, a); for (size_t i = 0; i < a.size(); i++) out[i] = a[i];
}
// power-aware mapping (see PowerCtx): alpha has aig size() entries
void* evo_map_pw(void* lib, void* aig, const double* area_override, int delay_obj, int max_cuts, int recovery, double slack, double target, int pareto_k,
                 const float* alpha, double k_dyn, double wire_cap, double w_power, double cut_w_delay) {
    MapResult* R = new MapResult(); PowerCtx pw; pw.alpha = alpha; pw.k_dyn = k_dyn; pw.wire_cap = wire_cap; pw.w_power = w_power; pw.cut_w_delay = cut_w_delay;
    MapJob job{(const Aig*)aig, (const MapLib*)lib, area_override, delay_obj, max_cuts, recovery, R, slack, target, nullptr, pareto_k, &pw};
    pthread_attr_t attr; pthread_attr_init(&attr); pthread_attr_setstacksize(&attr, (size_t)1 << 29);
    pthread_t th; if (pthread_create(&th, &attr, map_thread, &job) == 0) pthread_join(th, nullptr); else map_thread(&job);
    pthread_attr_destroy(&attr);
    return R;
}
// sizing with LR knobs and an optional power term. alpha_net: per net toggle rates (NULL = power-unaware)
int evo_size_pw(void* lib, void* nl, int* type_inout, double period, double unc, double in_slew, double wire_cap, double target, int iters, double area_per_delay,
                int mode, int polish, double lr_W, double lr_eta, const float* alpha_net, double k_dyn, double leak_scale, double w_power, double* info) {
    TNl* N = (TNl*)nl; TCons C; C.period = period; C.unc = unc; C.in_slew = in_slew; C.wire_cap = wire_cap;
    Sizer Z(*(TLib*)lib, *N, C, type_inout); Z.lrW = lr_W; Z.lrEta = lr_eta;
    if (alpha_net && w_power != 0.0) { Z.pw.alpha = alpha_net; Z.pw.k_dyn = k_dyn; Z.pw.leak_scale = leak_scale; Z.pw.w_power = w_power; }
    if (!Z.S.loop_free) return 1;
    if (mode == 1) { Z.info.area_before = Z.area(); Z.sta(); Z.info.p_before = Z.S.min_period; Z.greedy(target, 200, 6, 1e-4); Z.info.p_after = Z.S.min_period; Z.info.area_after = Z.area(); Z.info.wns_after = Z.S.wns; Z.info.met = target > 0 ? Z.S.min_period <= target : 1; }
    else Z.run(target, iters, area_per_delay, polish);
    int sw = 0; for (int i = 0; i < N->nc; i++) { if (Z.type[i] != type_inout[i]) sw++; type_inout[i] = Z.type[i]; }
    info[0] = Z.info.p_before; info[1] = Z.info.p_after; info[2] = Z.info.area_before; info[3] = Z.info.area_after; info[4] = Z.info.wns_after; info[5] = sw; info[6] = Z.info.iters; info[7] = Z.info.sta_runs; info[8] = Z.info.met;
    return 0;
}
// out: [dyn_uW, leak_uW, total_uW, total_cap_pF]
void evo_power_report(void* lib, void* nl, const int* type, const float* alpha_net, double k_dyn, double leak_scale, double wire_cap, double* out) {
    TNl* N = (TNl*)nl; std::vector<int> t(type, type + N->nc); PowerRep r = power_report(*(TLib*)lib, *N, t, alpha_net, k_dyn, leak_scale, wire_cap);
    out[0] = r.dyn_uw; out[1] = r.leak_uw; out[2] = r.total_uw; out[3] = r.cap_pf;
}
// batched NLDM interpolation / truth-table helpers (exposed for the parity tests)
void evo_nldm_batch(int n, const double* x1, int n1, const double* x2, int n2, const double* v, const double* xs, const double* ys, double* out, int use_simd) {
    std::vector<simd::NldmReq> q(n); for (int i = 0; i < n; i++) q[i] = {x1, n1, x2, n2, v, xs[i], ys[i]};
    if (use_simd) simd::nldm_batch(n, q.data(), out); else for (int i = 0; i < n; i++) out[i] = simd::nldm_ref(q[i]);
}
void evo_npn_sig_batch(int n, const uint64_t* tt, const uint8_t* m, uint32_t* out, int use_simd) {
    if (use_simd) simd::npn_sig_batch(n, tt, m, out); else for (int i = 0; i < n; i++) out[i] = simd::npn_sig_ref(tt[i], m[i]);
}
void evo_tt_and_pol(int n, const uint64_t* a, const uint64_t* b, const uint64_t* full, const uint8_t* fl, uint64_t* out, int use_simd) {
    if (use_simd) simd::tt_and_pol(n, a, b, full, fl, out); else simd::tt_and_pol_ref(n, a, b, full, fl, out);
}

// ---- tile generators
void* evo_gen_mac_pipe(int w, int rows_per_stage) {
    Aig* g = new Aig(gen_mac_pipe(w, rows_per_stage)); g->release_strash(); return g;
}
void* evo_gen_irregular(uint64_t seed, int target, int ni, int nout, int reg_every, int regs_per_rank) { return new Aig(gen_irregular(seed, target, ni, nout, reg_every, regs_per_rank)); }

// ---- hierarchical flow
void* evo_hlib_new(void* maplib, void* tlib, int n_ml, const int* ml2tl, int ff_tl, int n_tl, const uint64_t* tt, const uint8_t* lib_hash) {
    HierLib* H = new HierLib(); H->ML = (const MapLib*)maplib; H->TL = (const TLib*)tlib; H->ml2tl.assign(ml2tl, ml2tl + n_ml); H->ff_tl = ff_tl; H->tt.assign(tt, tt + n_tl);
    std::memcpy(H->lib_hash, lib_hash, 32); return H;
}
void evo_hlib_free(void* h) { delete (HierLib*)h; }
int evo_hier_nparams() { return (int)P_COUNT; }
void evo_hier_default_params(double* P) { default_params(P); }
static int copy_out(const std::string& s, char* buf, int cap) { if (cap > 0) { std::strncpy(buf, s.c_str(), cap - 1); buf[cap - 1] = 0; } return (int)s.size(); }
int evo_hier_run(void* hlib, const double* P, const char* store_path, char* json, int jcap, char* err, int ecap) {
    HierResult R; std::string e; bool ok = run_hier(*(HierLib*)hlib, P, store_path, R, &e);
    if (!ok) { copy_out(e, err, ecap); return 1; }
    copy_out(hier_json(R), json, jcap); return 0;
}
// one tile through the whole pipeline (tests / the AI tuner's inner loop): result as JSON
static int tile_run(void* hlib, void* aig, const double* P, const char* store_path, char* json, int jcap, bool greedy_polish) {
    TileStore st; std::string e; if (!st.create(store_path, &e)) return 2;
    CertCache certs; certs.store = &st; TileRes r; uint64_t id = 0; bool ok = run_tile(*(HierLib*)hlib, *(const Aig*)aig, P, st, certs, r, &id, greedy_polish);
    char b[2048];
    std::snprintf(b, sizeof b, "{\"ok\":%d,\"status\":%d,\"id\":\"%016llx\",\"ands_spec\":%ld,\"ands_opt\":%ld,\"cells\":%ld,\"ffs\":%ld,\"area_um2\":%.3f,\"wns_ns\":%.6f,\"min_period_ns\":%.6f,"
        "\"dyn_uw\":%.6f,\"leak_uw\":%.6f,\"swaps\":%d,\"area_recovery_swaps\":%d,\"lec\":%d,\"lec_hit\":%d,\"ilm_cells\":%d,\"ilm_ffs\":%d,\"ilm_reduction_pct\":%.3f,\"mapped_bytes\":%zu,\"shell_bytes\":%zu,"
        "\"pk_opt\":%.0f,\"pk_map\":%.0f,\"pk_size\":%.0f,\"pk_lec\":%.0f,\"rss_pre_map\":%.0f,\"ilm_power_err\":%.3e,\"t_total\":%.3f,\"t_opt\":%.3f,\"t_map\":%.3f,\"t_size\":%.3f,\"t_lec\":%.3f,\"rss_peak_mb\":%.1f}",
        ok ? 1 : 0, r.status, (unsigned long long)id, r.ands_spec, r.ands_opt, r.cells, r.ffs, r.area, r.wns, r.min_period, r.dyn_uw, r.leak_uw, r.sizing_swaps, r.area_recovery_swaps, r.lec, r.lec_hit ? 1 : 0,
        r.ilm_cells, r.ilm_ffs, r.ilm_reduction, r.mapped_bytes, r.shell_bytes, r.pk_opt, r.pk_map, r.pk_size, r.pk_lec, r.rss_pre_map, r.ilm_power_err, r.t_total, r.t_opt, r.t_map, r.t_size, r.t_lec, r.rss_peak_bytes / 1048576.0);
    copy_out(b, json, jcap); return st.close() && ok ? 0 : 1;
}
int evo_tile_run(void* hlib, void* aig, const double* P, const char* store_path, char* json, int jcap) {
    return tile_run(hlib, aig, P, store_path, json, jcap, true);
}
int evo_tile_run_lr(void* hlib, void* aig, const double* P, const char* store_path, char* json, int jcap) {
    return tile_run(hlib, aig, P, store_path, json, jcap, false);
}
// verify every record of a store against its SHA-256; returns the record count (or -1 when a record is corrupt)
long evo_store_verify(const char* path) {
    TileStore st; std::string e; if (!st.open_existing(path, false, &e)) return -2;
    long n = 0; for (const auto& ent : st.index()) { if (!st.verify(ent.kind, ent.id)) return -1; n++; } return n;
}
size_t evo_rss_now() { return current_rss_bytes(); }
size_t evo_rss_peak() { return peak_rss_bytes(); }


// ---- distributed layer: store access for workers/master, and the partitioned "finish" stage
void* evo_store_open(const char* path, int create) { TileStore* s = new TileStore(); std::string e; bool ok = create ? s->create(path, &e) : s->open_existing(path, true, &e); if (!ok) { delete s; return nullptr; } return s; }
int evo_store_put(void* h, int kind, uint64_t id, const void* data, size_t n) { return ((TileStore*)h)->put((uint32_t)kind, id, data, n) ? 0 : 1; }
int evo_store_close(void* h) { TileStore* s = (TileStore*)h; bool ok = s->close(); delete s; return ok ? 0 : 1; }
// size of a record (or -1); with buf != NULL and cap >= size the payload is copied out
long evo_store_get(const char* path, int kind, uint64_t id, void* buf, size_t cap) {
    TileStore st; std::string e; if (!st.open_existing(path, false, &e)) return -2;
    TileStore::Reader r; if (!st.map((uint32_t)kind, id, r)) return -1;
    long n = (long)r.size; if (buf && cap >= r.size && r.size) std::memcpy(buf, r.data, r.size); st.release(r); return n;
}
int evo_hier_finish(void* hlib, const double* P, const char* store_path, int nparts, const uint64_t* ids, const int* ni, const int* no, const int* chain_off, const int64_t* count, const int* lec,
                    char* json, int jcap, char* err, int ecap) {
    std::vector<PartSpec> parts; for (int i = 0; i < nparts; i++) parts.push_back({ids[i], ni[i], no[i], chain_off[i], count[i], lec[i]});
    HierResult R; std::string e; if (!finish_hier(*(HierLib*)hlib, P, store_path, parts, R, &e)) { copy_out(e, err, ecap); return 1; }
    copy_out(hier_json(R), json, jcap); return 0;
}


// list the records of a closed store: fills kinds/ids/sizes (up to cap) and returns the record count (or -2 when unreadable)
long evo_store_list(const char* path, int* kinds, uint64_t* ids, uint64_t* sizes, long cap) {
    TileStore st; std::string e; if (!st.open_existing(path, false, &e)) return -2;
    auto ix = st.index(); long n = 0; for (auto& ent : ix) { if (n < cap) { kinds[n] = (int)ent.kind; ids[n] = ent.id; sizes[n] = ent.size; } n++; } return n;
}
long evo_store_extents(const char* path, uint64_t* records, long cap) {
    TileStore st; if (!st.open_existing(path, false)) return -1;
    auto index = st.index();
    for (size_t i = 0; i < index.size() && i < (size_t)cap; ++i) {
        records[4*i] = index[i].kind; records[4*i+1] = index[i].id;
        records[4*i+2] = index[i].off; records[4*i+3] = index[i].size;
    }
    return (long)index.size();
}

// ---- v14: GlobalNetId hook, macro-tile composition, SoC-order stitched finish
uint64_t evo_gid_make(uint32_t tile_id, uint32_t local_id) { return make_global_net_id(tile_id, local_id); }
uint32_t evo_gid_tile(uint64_t g) { return gid_tile(g); }
uint32_t evo_gid_local(uint64_t g) { return gid_local(g); }
void evo_gid_make_batch(long n, const uint32_t* tile, const uint32_t* local, uint64_t* out) { for (long i = 0; i < n; i++) out[i] = make_global_net_id(tile[i], local[i]); }
void evo_gid_split_batch(long n, const uint64_t* g, uint32_t* tile, uint32_t* local) { for (long i = 0; i < n; i++) { tile[i] = gid_tile(g[i]); local[i] = gid_local(g[i]); } }

// compose one macro-tile from stored member records. stats[0..9] = cells_full, ffs_full, cells_kept, ffs_kept, n_in, n_out, miter_verdict, miter_pairs, shell_bytes, reduction_pct; cert_out: 200 bytes
static int macro_compose(TileStore& store, const uint8_t* lib_hash, int k, const uint64_t* members, const int* lec, const uint8_t* digests,
                         uint64_t* id_out, double* stats, uint8_t* cert_out, char* detail, int dcap, char* err, int ecap) {
    MacroOut O; std::string e; std::vector<uint64_t> m(members, members + k); std::vector<int> l(lec, lec + k);
    if (!compose_macro(store, lib_hash, m, l, digests, O, &e)) { copy_out(e, err, ecap); return 1; }
    *id_out = O.id; stats[0] = O.cells_full; stats[1] = O.ffs_full; stats[2] = O.cells_kept; stats[3] = O.ffs_kept; stats[4] = O.n_in; stats[5] = O.n_out; stats[6] = O.miter_verdict; stats[7] = (double)O.miter_pairs;
    stats[8] = (double)O.shell_bytes; stats[9] = O.reduction; std::memcpy(cert_out, &O.cert, sizeof(Certificate)); copy_out(O.miter_detail, detail, dcap); return 0;
}
int evo_macro_compose(const char* path, const uint8_t* lib_hash, int k, const uint64_t* members, const int* lec, const uint8_t* digests,
                       uint64_t* id, double* stats, uint8_t* cert, char* detail, int dcap, char* err, int ecap) {
    TileStore store; std::string e;
    if (!store.open_existing(path, true, &e)) { copy_out(e, err, ecap); return 1; }
    if (macro_compose(store, lib_hash, k, members, lec, digests, id, stats, cert, detail, dcap, err, ecap)) return 1;
    if (!store.close()) { copy_out("cannot close macro tile store", err, ecap); return 1; }
    return 0;
}
int evo_macro_compose_open(void* store, const uint8_t* lib_hash, int k, const uint64_t* members, const int* lec, const uint8_t* digests,
                            uint64_t* id, double* stats, uint8_t* cert, char* detail, int dcap, char* err, int ecap) {
    return macro_compose(*(TileStore*)store, lib_hash, k, members, lec, digests, id, stats, cert, detail, dcap, err, ecap);
}
int evo_hier_finish_seq(void* hlib, const double* P, const char* store_path, int n, const uint64_t* ids, const int* ni, const int* no, int nu, const uint64_t* uids, const int* ulec,
                        char* json, int jcap, char* err, int ecap) {
    SeqPart S; S.ids.assign(ids, ids + n); S.ni.assign(ni, ni + n); S.no.assign(no, no + n);
    HierResult R; std::string e; if (!finish_seq(*(HierLib*)hlib, P, store_path, S, std::vector<uint64_t>(uids, uids + nu), std::vector<int>(ulec, ulec + nu), R, &e)) { copy_out(e, err, ecap); return 1; }
    copy_out(hier_json(R), json, jcap); return 0;
}
int evo_sizeof_certificate() { return (int)sizeof(Certificate); }

int evo_hier_finish_regions(void* hlib, const double* P, const char* path, const char* catalog, int width,
                            int n, const uint64_t* ids, const int* ni, const int* no, int nu, const uint64_t* uids, const int* ulec,
                            const uint8_t* digests, char* json, int jcap, char* err, int ecap) {
    SeqPart S{{ids, ids + n}, {ni, ni + n}, {no, no + n}};
    std::unordered_map<uint64_t, int> proved;
    std::unordered_map<uint64_t, const uint8_t*> child_digests;
    for (int j = 0; j < nu; ++j) { proved.emplace(uids[j], ulec[j]); child_digests.emplace(uids[j], digests + (size_t)j * 32); }
    HierResult R; RegionStats stats; std::string e;
    if (!finish_regions(*(HierLib*)hlib, P, path, catalog, S, width, proved, child_digests, R, stats, &e)) {
        copy_out(e, err, ecap); return 1;
    }
    std::string out = hier_json(R); out.pop_back();
    out += ",\"l1_cells\":" + std::to_string(stats.l1_cells) + ",\"l2_cells\":" + std::to_string(stats.l2_cells)
        + ",\"region_local_verdict\":" + std::to_string(stats.local_verdict) + ",\"region_local_types\":" + std::to_string(stats.local_types)
        + ",\"region_local_pairs\":" + std::to_string(stats.local_pairs) + ",\"region_local_sat_calls\":" + std::to_string(stats.local_sat_calls)
        + ",\"catalog_bytes\":" + std::to_string(stats.catalog_bytes) + "}";
    copy_out(out, json, jcap); return 0;
}


}  // extern "C"
