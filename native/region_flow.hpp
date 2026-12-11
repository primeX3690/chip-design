// Bounded-region ILM extraction, STA budget propagation and compositional LEC.
#pragma once
#include "macro_flow.hpp"
#include <limits>
#include <unordered_set>

namespace evo {

struct RegionStats {
    int64_t l1_cells = 0, l2_cells = 0, local_pairs = 0, local_sat_calls = 0, catalog_bytes = 0;
    int local_verdict = 1, local_types = 0;
};

inline int combine_verdict(int a, int b) {
    return a == 0 || b == 0 ? 0 : a == 2 || b == 2 ? 2 : 1;
}

inline bool read_region_wiring(TileStore& catalog, size_t shard, size_t first, const SeqPart& S,
                               TopDesign& I, std::vector<GlobalNetId>& incoming, std::string* err) {
    TileStore::Reader r;
    if (!catalog.map(TK_BLOB, shard, r)) { if (err) *err = "missing boundary CSR shard"; return false; }
    const size_t k = S.ids.size(), words = k + 1 + I.pnets.size();
    bool ok = r.size == words * sizeof(uint64_t);
    if (ok) {
        const auto* ptr = reinterpret_cast<const uint64_t*>(r.data);
        const uint64_t* pins = ptr + k + 1;
        ok = ptr[k] == I.pnets.size();
        for (size_t i = 0; i < k && ok; ++i) {
            ok = ptr[i] == I.inst_off[i];
            for (int o = 0; o < S.no[i] && ok; ++o)
                ok = pins[I.inst_off[i] + S.ni[i] + o] == make_global_net_id((uint32_t)(first + i), o);
        }
        if (ok) {
            incoming.assign(pins, pins + S.ni.front());
            for (size_t i = 1; i < k; ++i) for (int p = 0; p < S.ni[i]; ++p) {
                const auto gid = pins[I.inst_off[i] + p];
                const size_t tile = gid_tile(gid), port = gid_local(gid);
                const size_t j = tile - first;
                I.pnets[I.inst_off[i] + p] = j < k && port < (size_t)S.no[j]
                    ? I.pnets[I.inst_off[j] + S.ni[j] + port] : I.n_nets++;
            }
        }
    }
    catalog.release(r);
    if (!ok && err) *err = "invalid boundary CSR shard";
    return ok;
}

inline bool extract_region(const TLib& L, TileStore& store, const SeqPart& S, uint64_t id,
                           const GlobalCfg& cfg, int64_t& l1, int64_t& l2, std::string* err) {
    auto fail = [&](const char* message) { if (err) *err = message; return false; };
    IlmShell full;
    {
        std::vector<IlmShell> children(S.ids.size());
        for (size_t i = 0; i < S.ids.size(); ++i) {
            TileStore::Reader r;
            if (!store.map(TK_ILM, S.ids[i], r)) return fail("missing macro ILM");
            bool ok = des_shell(r.data, r.size, children[i]); store.release(r);
            if (!ok || children[i].n_in_ports != S.ni[i] || children[i].n_out_ports != S.no[i])
                return fail("invalid macro ILM port signature");
        }
        if (!compose_shells(children, full, err)) return false;
    }
    l1 = (int64_t)full.nl.nc + full.nl.nff;
    IlmShell shell;
    {
        Sta sta; sta.prepare(L, full.nl, {cfg.period, cfg.unc, cfg.in_slew, cfg.wire_cap});
        if (!sta.loop_free) return fail("combinational loop in region ILM");
        sta.run(full.type); sta.backward(full.type);
        ScratchArena& arena = tls_arena(); auto mark = arena.mark();
        extract_ilm(L, full.nl, full.type, sta, full.nl.alpha, cfg.k_dyn, cfg.leak_scale,
                    shell, full.n_in_ports, full.n_out_ports);
        arena.release_to(mark); arena.trim_pages();
    }
    l2 = (int64_t)shell.cells_kept + shell.ffs_kept;
    TileStore::Writer w; Ser bytes; ser_shell(bytes, shell);
    if (!store.begin(TK_ILM, id, bytes.n, w)) return fail("cannot write region ILM");
    Ser payload; payload.p = w.data; ser_shell(payload, shell);
    return store.commit(w) || fail("cannot commit region ILM");
}

struct RegionType {
    SeqPart seq;
    uint64_t id = 0;
    int64_t count = 0, l1 = 0, l2 = 0;
};

inline bool finish_regions(const HierLib& H, const double* P, const std::string& path, const std::string& catalog_path,
                           const SeqPart& macros, size_t width, const std::unordered_map<uint64_t, int>& proved,
                           const std::unordered_map<uint64_t, const uint8_t*>& digests, HierResult& R, RegionStats& stats,
                           std::string* err) {
    auto fail = [&](const char* message) { if (err) *err = message; return false; };
    if (!width || width > 32 || macros.ids.empty()) return fail("invalid region size or empty design");
    Tm total;
    TileStore store, catalog;
    if (!store.open_existing(path, true, err) || !catalog.open_existing(catalog_path, false, err)) return false;
    stats.catalog_bytes = catalog.bytes();
    GlobalCfg cfg;
    cfg.period = P[P_PERIOD]; cfg.unc = P[P_UNC]; cfg.in_slew = P[P_IN_SLEW]; cfg.wire_cap = P[P_WIRE_CAP];
    cfg.size_iters = (int)P[P_SIZE_ITERS]; cfg.w_power = P[P_SZ_W_POWER];
    cfg.k_dyn = 0.5 * P[P_VDD] * P[P_VDD] * P[P_FREQ_MHZ]; cfg.leak_scale = P[P_LEAK_SCALE];
    cfg.cache_bytes = (size_t)(P[P_GLOBAL_CACHE_MB] * 1048576.0); cfg.lr_W = P[P_LR_W]; cfg.lr_eta = P[P_LR_ETA];
    cfg.do_size = false;
    cfg.greedy_polish = false;
    std::vector<RegionType> types;
    std::unordered_map<uint64_t, size_t> type_by_id;
    std::unordered_map<uint64_t, int> region_proofs;
    SeqPart top;
    std::vector<std::vector<GlobalNetId>> inputs;
    std::unordered_map<uint32_t, size_t> output_region;
    R.tile_lec_all = 1;
    for (auto& kv : proved) R.tile_lec_all &= kv.second == 1;
    Tm formal;
    for (size_t first = 0; first < macros.ids.size(); first += width) {
        size_t end = std::min(first + width, macros.ids.size());
        SeqPart S{{macros.ids.begin() + first, macros.ids.begin() + end},
                  {macros.ni.begin() + first, macros.ni.begin() + end},
                  {macros.no.begin() + first, macros.no.begin() + end}};
        TopDesign G, I;
        if (!mk_seq_top(S.ids, S.ni, S.no, 0, G, err) || !mk_seq_top(S.ids, S.ni, S.no, 1, I, err)) return false;
        inputs.emplace_back();
        if (!read_region_wiring(catalog, top.ids.size(), first, S, I, inputs.back(), err)) return false;
        if (P[P_MISWIRE] == 2 && first == 0 && S.ids.size() > 1 && S.ni[1] > 1)
            std::swap(I.pnets[I.inst_off[1]], I.pnets[I.inst_off[1] + 1]);
        MiterResult local = boundary_miter(G, I, proved);
        stats.local_verdict = combine_verdict(stats.local_verdict, local.verdict); stats.local_pairs += local.pairs;
        stats.local_sat_calls += local.sat_calls;
        uint8_t spec[32]; Sha256 hash;
        const char tag[] = "evohdl-region-v1|in[p]=out[p%no_prev]";
        hash.update(tag, sizeof tag - 1); hash.update(H.lib_hash, 32);
        hash.update(S.ids.data(), S.ids.size() * sizeof(uint64_t));
        hash.update(S.ni.data(), S.ni.size() * sizeof(int)); hash.update(S.no.data(), S.no.size() * sizeof(int)); hash.final(spec);
        uint64_t id; std::memcpy(&id, spec, sizeof id);
        auto inserted = type_by_id.emplace(id, types.size());
        top.ids.push_back(id); top.ni.push_back(S.ni.front()); top.no.push_back(S.no.back());
        output_region.emplace((uint32_t)(end - 1), top.ids.size() - 1);
        if (inserted.second) {
            if (store.has(TK_ILM, id)) return fail("region id collides with a stored ILM");
            Certificate c{};
            std::memcpy(c.spec, spec, 32); std::memcpy(c.lib, H.lib_hash, 32);
            Sha256 impl; for (uint64_t child : S.ids) impl.update(digests.at(child), 32);
            impl.put(local.verdict); impl.put(local.mismatches); impl.final(c.impl);
            cert_key(c.spec, c.impl, c.lib, c.key);
            c.verdict = local.verdict; c.sat_checks = local.pairs; c.sat_calls = local.sat_calls; digest_certificate(c);
            uint64_t cid; std::memcpy(&cid, c.key, sizeof cid);
            if (!store.put(TK_CERT, cid, &c, sizeof c)) return fail("cannot write region certificate");
            region_proofs[id] = local.verdict;
            types.push_back({std::move(S), id});
        } else {
            region_proofs[id] = combine_verdict(region_proofs[id], local.verdict);
        }
        types[inserted.first->second].count++;
    }
    catalog.close();
    stats.local_types = (int)types.size();
    TopDesign G, I;
    if (!mk_seq_top(top.ids, top.ni, top.no, 0, G, err) || !mk_seq_top(top.ids, top.ni, top.no, 1, I, err)) return false;
    for (size_t i = 0; i < inputs.size(); ++i) for (size_t p = 0; p < inputs[i].size(); ++p) {
        auto gid = inputs[i][p]; uint32_t tile = gid_tile(gid), port = gid_local(gid);
        int net = -1;
        if (tile == GID_PI_TILE && port < I.pi_nets.size()) net = I.pi_nets[port];
        auto source = output_region.find(tile);
        if (source != output_region.end() && port < (uint32_t)top.no[source->second])
            net = I.pnets[I.inst_off[source->second] + top.ni[source->second] + port];
        I.pnets[I.inst_off[i] + p] = net >= 0 ? net : I.n_nets++;
    }
    if (P[P_MISWIRE] == 1) {
        size_t k = std::min<size_t>(1, top.ids.size() - 1);
        if (top.ni[k] > 1) std::swap(I.pnets[I.inst_off[k]], I.pnets[I.inst_off[k] + 1]);
    }
    R.miter = boundary_miter(G, I, region_proofs);
    R.seconds_lec_top = formal.lap();
    const TLib& L = *H.TL;
    Tm timing;
    for (auto& t : types) if (!extract_region(L, store, t.seq, t.id, cfg, t.l1, t.l2, err)) return false;
    GlobalResult sizing;
    const int rounds = P[P_GLOBAL_SIZE] > 0 ? 2 : 0;
    double before = 0.;
    int64_t sta_runs = 0;
    for (int round = 0; round <= rounds; ++round) {
        TimingBudgets region_budgets, macro_budgets;
        GlobalResult top_sta;
        if (!global_sta(L, store, G, cfg, top_sta, err, &region_budgets)) return false;
        R.glob = top_sta; R.glob.tns = 0;
        sta_runs += top_sta.sta_runs;
        std::vector<uint64_t> dirty;
        {
            ShellCache cache(L, store, cfg);
            for (auto& t : types) {
                TopDesign local;
                if (!mk_seq_top(t.seq.ids, t.seq.ni, t.seq.no, 0, local, err)) return false;
                apply_budget(local, region_budgets.at(t.id), cfg);
                GlobalResult local_sta;
                if (!global_sta(L, store, local, cfg, local_sta, err, round < rounds ? &macro_budgets : nullptr, &cache)) return false;
                R.glob.wns = std::min(R.glob.wns, local_sta.wns);
                R.glob.tns += local_sta.tns * t.count;
                sta_runs += local_sta.sta_runs;
            }
            if (round == 0) before = R.glob.wns;
            if (round < rounds) {
                ++sizing.size_rounds;
                if (!size_boundaries(L, store, cache, cfg, macro_budgets, sizing, dirty, err, H.tt.data())) return false;
            }
        }
        if (dirty.empty()) break;
        const std::unordered_set<uint64_t> changed(dirty.begin(), dirty.end());
        for (auto& t : types) if (std::any_of(t.seq.ids.begin(), t.seq.ids.end(), [&](uint64_t id) { return changed.count(id); }))
            if (!extract_region(L, store, t.seq, t.id, cfg, t.l1, t.l2, err)) return false;
    }
    for (const auto& t : types) { stats.l1_cells += t.count * t.l1; stats.l2_cells += t.count * t.l2; }
    R.glob.min_period = cfg.period - R.glob.wns; R.glob.wns_before_size = before;
    R.glob.dirty_cells = sizing.dirty_cells; R.glob.dirty_modules = sizing.dirty_modules; R.glob.size_rounds = sizing.size_rounds;
    R.glob.sta_runs = (long)sta_runs; R.glob.boundary_cells = stats.l2_cells;
    R.instances = (long)top.ids.size(); R.unique_modules = (long)types.size();
    R.seconds_global = timing.lap(); R.seconds = total.lap();
    R.store_mb = store.bytes() / 1048576.0; R.evictions = (long)store.evictions();
    R.peak_rss_mb = peak_rss_bytes() / 1048576.0;
    return store.close() || fail("cannot close region tile store");
}

}  // namespace evo
