// macro_flow.hpp -- store-level drivers of the macro-tile layer (v14): SoC-order stitched finish and macro-tile composition into the TileStore.
// Needs tile_flow.cpp (finish_common); the pure data-structure parts (compose_shells, mk_seq_top, GlobalNetId) live in macro.hpp and are unit-tested by selftest.cpp.
#pragma once
#include <chrono>
#include "macro.hpp"
#include "sha256.hpp"
#include "tile_flow.hpp"

namespace evo {

// distributed master: every record is in the store; stitch the placements in SoC order, global ILM STA + boundary sizing, boundary miter
inline bool finish_seq(const HierLib& HL, const double* P, const std::string& store_path, const SeqPart& S, const std::vector<uint64_t>& uids, const std::vector<int>& ulec, HierResult& R, std::string* err) {
    Tm total; R = HierResult(); R.store_path = store_path;
    TileStore store; std::string e2; if (!store.open_existing(store_path, true, &e2)) { if (err) *err = "cannot open tile store: " + e2; return false; }
    std::unordered_map<uint64_t, int> proved; R.tile_lec_all = 1;
    for (size_t i = 0; i < uids.size(); i++) { proved[uids[i]] = ulec[i]; if (ulec[i] != 1) R.tile_lec_all = 0; }
    R.instances = (long)S.ids.size(); R.unique_modules = (long)proved.size();
    TopDesign G, I0; if (!mk_seq_top(S.ids, S.ni, S.no, 0, G, err) || !mk_seq_top(S.ids, S.ni, S.no, 1, I0, err)) return false;
    if (!finish_common(HL, P, store, std::move(G), std::move(I0), proved, R, err)) return false;
    store.close(); R.store_mb = store.bytes() / 1048576.0; R.evictions = (long)store.evictions(); R.peak_rss_mb = peak_rss_bytes() / 1048576.0; R.seconds = total.lap();
    return true;
}

// ---------------------------------------------------------------------------------------------------------------- macro-tile record
struct MacroOut {
    uint64_t id = 0; Certificate cert; int miter_verdict = 2; long miter_pairs = 0; std::string miter_detail;
    int cells_full = 0, ffs_full = 0, cells_kept = 0, ffs_kept = 0, n_in = 0, n_out = 0; size_t shell_bytes = 0; double seconds = 0, reduction = 0;
};

// members: ids of already stored member records (ILM shells), lec: member certificate verdicts, digests: 32 bytes per member (their certificate digests)
inline bool compose_macro(TileStore& store, const uint8_t lib_hash[32], const std::vector<uint64_t>& members, const std::vector<int>& lec, const uint8_t* digests, MacroOut& O, std::string* err) {
    auto t0 = std::chrono::steady_clock::now(); O = MacroOut();
    auto fail = [&](const std::string& s) { if (err) *err = s; return false; };
    const size_t K = members.size(); std::vector<IlmShell> M(K);
    for (size_t j = 0; j < K; j++) { TileStore::Reader r; if (!store.map(TK_ILM, members[j], r)) return fail("missing member ILM record"); bool ok = des_shell(r.data, r.size, M[j]); store.release(r); if (!ok) return fail("corrupt member ILM record"); }
    // canonical id: library || tag || member ids in order  (wiring rule is part of the tag)
    uint8_t spec[32]; { Sha256 s; s.update(lib_hash, 32); static const char tag[] = "evohdl-macro-v1|in[p]=out[p%no_prev]"; s.update(tag, sizeof tag - 1); uint64_t k = K; s.put(k); s.update(members.data(), K * 8); s.final(spec); }
    std::memcpy(&O.id, spec, 8);
    // Compare the spec chain with the port sources emitted by shell composition.
    std::vector<int> ni(K), no(K); std::unordered_map<uint64_t, int> proved; bool all_members = true;
    for (size_t j = 0; j < K; j++) { ni[j] = M[j].n_in_ports; no[j] = M[j].n_out_ports; proved[members[j]] = lec[j]; if (lec[j] != 1) all_members = false; }
    IlmShell sh; std::vector<int32_t> input_sources;
    if (!compose_shells(M, sh, err, &input_sources)) return false;
    M.clear(); M.shrink_to_fit();
    TopDesign G, I; std::string te; MiterResult mr;
    if (mk_seq_top(members, ni, no, 0, G, &te) && mk_seq_top(members, ni, no, 1, I, &te)) {
        size_t source = 0;
        for (size_t j = 1; j < K; ++j) for (int p = 0; p < ni[j]; ++p)
            I.pnets[I.inst_off[j] + p] = I.pnets[I.inst_off[j - 1] + ni[j - 1] + input_sources[source++]];
        mr = boundary_miter(G, I, proved);
    } else { mr.verdict = 2; mr.detail = te; }
    O.miter_verdict = mr.verdict; O.miter_pairs = mr.pairs; O.miter_detail = mr.detail;
    { Ser d; ser_shell(d, sh); TileStore::Writer w; if (!store.begin(TK_ILM, O.id, d.n, w)) return fail("store write failed"); Ser s; s.p = w.data; ser_shell(s, sh); if (!store.commit(w)) return fail("store commit failed"); O.shell_bytes = d.n; }
    if (!store.put(TK_BLOB, O.id ^ 0x4D454D4252ull, members.data(), K * sizeof(uint64_t))) return fail("cannot write macro member table");
    Certificate& c = O.cert; std::memset(&c, 0, sizeof c); std::memcpy(c.spec, spec, 32);
    { Sha256 s; s.update(digests, K * 32); s.update(input_sources.data(), input_sources.size() * sizeof(int32_t)); s.put(mr.verdict); s.final(c.impl); }
    std::memcpy(c.lib, lib_hash, 32); cert_key(c.spec, c.impl, c.lib, c.key);
    c.verdict = (all_members && mr.verdict == 1) ? 1 : (mr.verdict == 0 ? 0 : 2); c.sat_checks = mr.pairs; c.sat_calls = mr.sat_calls; c.conflict_limit = 0;
    c.seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    digest_certificate(c);
    { uint64_t cid; std::memcpy(&cid, c.key, 8); if (!store.put(TK_CERT, cid, &c, sizeof c)) return fail("cannot write macro certificate"); }
    O.cells_full = sh.cells_full; O.ffs_full = sh.ffs_full; O.cells_kept = sh.cells_kept; O.ffs_kept = sh.ffs_kept; O.n_in = sh.n_in_ports; O.n_out = sh.n_out_ports; O.reduction = sh.reduction(); O.seconds = c.seconds;
    return true;
}

}  // namespace evo
