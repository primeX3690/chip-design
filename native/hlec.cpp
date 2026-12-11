// hlec.cpp -- implementation of hlec.hpp (included by api.cpp / selftest.cpp; every function is `inline`).
#include "hlec.hpp"
#include <chrono>
#include "fraig.hpp"
#include "netlist.hpp"
#include "sha256.hpp"

namespace evo {

inline void digest_certificate(Certificate& c) {
    Sha256 d; d.update(&c, offsetof(Certificate, digest));
    d.update(&c.verdict, offsetof(Certificate, seconds) - offsetof(Certificate, verdict));
    d.final(c.digest);
}

inline void hash_aig(const Aig& g, uint8_t out[32]) {
    Sha256 s; s.put(g.ni); s.put(g.nl); int n = g.size(); s.put(n);
    s.update(g.f0.data(), g.f0.size() * 4); s.update(g.f1.data(), g.f1.size() * 4);
    uint64_t no = g.outs.size(); s.put(no); s.update(g.outs.data(), g.outs.size() * 4);
    uint64_t nx = g.nexts.size(); s.put(nx); s.update(g.nexts.data(), g.nexts.size() * 4);
    s.update(g.latch_init.data(), g.latch_init.size() * 4); s.final(out);
}
inline void hash_mapped(const TNl& N, const std::vector<int>& type, uint8_t out[32]) {
    Sha256 s; s.put(N.nnets); s.put(N.nc); s.put(N.nff);
    auto v = [&](const std::vector<int>& x) { uint64_t c = x.size(); s.put(c); s.update(x.data(), x.size() * 4); };
    v(type); v(N.in); v(N.out); v(N.fftype); v(N.ffq); v(N.ffd); v(N.in_ids); v(N.out_ids); s.final(out);
}
inline void cert_key(const uint8_t spec[32], const uint8_t impl[32], const uint8_t lib[32], uint8_t out[32]) {
    Sha256 s; s.update(spec, 32); s.update(impl, 32); s.update(lib, 32); static const char tag[] = "evohdl-hlec-v1"; s.update(tag, sizeof tag - 1); s.final(out);
}

inline Certificate prove_tile(const TLib& L, const uint64_t* cell_tt, const Aig& spec, const TNl& nl, const std::vector<int>& type, const uint8_t lib_hash[32],
                              long conflict_limit, CertCache& cache, bool* hit) {
    Certificate c; std::memset(&c, 0, sizeof c);
    hash_aig(spec, c.spec); hash_mapped(nl, type, c.impl); std::memcpy(c.lib, lib_hash, 32); cert_key(c.spec, c.impl, c.lib, c.key);
    std::string k((const char*)c.key, 32);
    {
        std::lock_guard<std::mutex> g(cache.mu);
        auto it = cache.map.find(k);
        if (it != cache.map.end() && it->second.verdict == 1) { cache.hits++; if (hit) *hit = true; return it->second; }
        if (cache.store) {
            uint64_t id; std::memcpy(&id, c.key, 8); TileStore::Reader r;
            if (cache.store->map(TK_CERT, id, r)) {
                bool ok = r.size == sizeof(Certificate); Certificate d; if (ok) std::memcpy(&d, r.data, sizeof d); cache.store->release(r);
                if (ok && !std::memcmp(d.key, c.key, 32) && d.verdict == 1) { cache.map[k] = d; cache.hits++; if (hit) *hit = true; return d; }
            }
        }
        cache.misses++;
    }
    if (hit) *hit = false;
    auto t0 = std::chrono::steady_clock::now();
    std::vector<uint64_t> tt(nl.nc); std::vector<int> m(nl.nc);
    for (int i = 0; i < nl.nc; i++) { tt[i] = cell_tt[type[i]]; m[i] = L.cells[type[i]].nin; }
    FlatNl f; f.nnets = nl.nnets; f.ncells = nl.nc; f.tt = tt.data(); f.m = m.data(); f.in = nl.in.data(); f.out = nl.out.data();
    f.nin = (int)nl.in_ids.size(); f.in_ids = nl.in_ids.data(); f.nff = nl.nff; f.ff_q = nl.ffq.data(); f.ff_d = nl.ffd.data(); f.nout = (int)nl.out_ids.size(); f.out_ids = nl.out_ids.data();
    Aig impl; long st[2] = {0, 0}; int verdict = 2;
    if (nl_to_aig(f, impl)) {
        std::vector<int> cex; verdict = cec(spec, impl, conflict_limit, cex, st);
    }
    c.verdict = verdict; c.sat_checks = st[0]; c.sat_calls = st[1]; c.conflict_limit = (uint64_t)conflict_limit;
    c.seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    digest_certificate(c);
    {
        std::lock_guard<std::mutex> g(cache.mu); cache.map[k] = c;
        if (cache.store) { uint64_t id; std::memcpy(&id, c.key, 8); cache.store->put(TK_CERT, id, &c, sizeof c); }
    }
    return c;
}

inline MiterResult boundary_miter(const TopDesign& G, const TopDesign& I, const std::unordered_map<uint64_t, int>& proved) {
    MiterResult R;
    auto fail = [&](const std::string& s) { R.verdict = 2; R.detail = s; return R; };
    if (G.inst_module.size() != I.inst_module.size()) return fail("instance count differs");
    if (G.pi_nets.size() != I.pi_nets.size() || G.po_nets.size() != I.po_nets.size()) return fail("top-level port count differs");
    const size_t NI = G.inst_module.size();
    // cut variable numbering: primary inputs first, then every instance output port
    std::vector<int64_t> cutbase(NI + 1, 0); int64_t ncut = (int64_t)G.pi_nets.size();
    for (size_t i = 0; i < NI; i++) {
        uint64_t m = G.inst_module[i];
        if (I.inst_module[i] != m) { R.verdict = 0; R.first_inst = (long)i; R.detail = "instance " + std::to_string(i) + " instantiates a different module"; return R; }
        auto pg = G.ports.find(m), pi = I.ports.find(m);
        if (pg == G.ports.end() || pi == I.ports.end() || pg->second != pi->second) return fail("module port signature differs");
        auto pr = proved.find(m); if (pr == proved.end() || pr->second != 1) return fail("module without an EQUIVALENT certificate");
        cutbase[i] = ncut; ncut += pg->second.second;
    }
    R.cut_vars = ncut;
    auto build = [&](const TopDesign& T, std::vector<int32_t>& lit) -> bool {
        lit.assign(T.n_nets, -1);
        for (size_t j = 0; j < T.pi_nets.size(); j++) lit[T.pi_nets[j]] = (int32_t)j;
        for (size_t i = 0; i < NI; i++) { auto pp = T.ports.find(T.inst_module[i]); int ni = pp->second.first, no = pp->second.second;
            for (int o = 0; o < no; o++) { int32_t& d = lit[T.pnets[T.inst_off[i] + ni + o]]; if (d >= 0) return false; d = (int32_t)(cutbase[i] + o); } }
        return true;
    };
    std::vector<int32_t> lg, li;
    if (!build(G, lg)) return fail("golden: net driven twice");
    if (!build(I, li)) { R.verdict = 0; R.detail = "implementation: net driven by two ports (multi-driven)"; return R; }
    std::vector<std::pair<int32_t, int32_t>> bad; auto cmp = [&](int gn, int in_, long inst, long port) {
        R.pairs++; int32_t a = lg[gn], b = li[in_];
        if (a < 0 || b < 0 || a != b) { R.mismatches++; if (R.first_inst < 0 && R.mismatches == 1) { R.first_inst = inst; R.first_port = port; } if (bad.size() < 64) bad.push_back({a, b}); }
    };
    for (size_t i = 0; i < NI; i++) { auto pp = G.ports.find(G.inst_module[i]); int ni = pp->second.first;
        for (int p = 0; p < ni; p++) cmp(G.pnets[G.inst_off[i] + p], I.pnets[I.inst_off[i] + p], (long)i, p); }
    for (size_t j = 0; j < G.po_nets.size(); j++) cmp(G.po_nets[j], I.po_nets[j], -1, (long)j);
    if (R.mismatches == 0) { R.verdict = 1; R.detail = "boundary miter reduced to constant 0 by structural hashing over " + std::to_string(R.pairs) + " cut-point pairs"; return R; }
    // residual: SAT over the mismatching pairs (free cut variables -> distinct variables are never equal, the engine returns a counterexample)
    Aig m, z; std::map<int32_t, int> cuts;
    for (const auto& pr : bad) for (int32_t k : {pr.first, pr.second}) {
        if (k >= 0 && !cuts.count(k)) { cuts[k] = m.new_input(); z.new_input(); }
    }
    for (auto& pr : bad) { int a = pr.first >= 0 ? cuts.at(pr.first) : 0, b = pr.second >= 0 ? cuts.at(pr.second) : 1; m.outs.push_back(m.XOR(a, b)); z.outs.push_back(0); }
    std::vector<int> cex; long st[2]; int v = cec(m, z, 20000, cex, st);
    R.sat_calls = st[1];
    R.verdict = v == 0 ? 0 : 2; R.detail = std::to_string(R.mismatches) + " of " + std::to_string(R.pairs) + " boundary pairs differ (first: instance " + std::to_string(R.first_inst) + ", port " + std::to_string(R.first_port) + ")";
    return R;
}

}  // namespace evo
