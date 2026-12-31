// selftest.cpp -- standalone C++ tests of the native kernel data structures.   Build + run:  sh native/selftest.sh
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <map>
#include <random>
#include "aig.hpp"
#include "opt.hpp"
#include "map.hpp"
#include "choice.hpp"
#include "odc.hpp"
#include "bridge.hpp"
#include <thread>
#include "power.hpp"
#include "simd.hpp"
#include "sta.hpp"
#include "tile_store.cpp"
#include "ilm.cpp"
#include "hlec.cpp"
#include "macro.hpp"
#include "logic_locking.cpp"
#include "safe_fsm.cpp"
#include "sca_shield.cpp"
#include "set_filter.cpp"
#include "tmr_radhard.cpp"
#include "sta.cpp"
#include "cryo_lib.cpp"
#include "cryo_opt.cpp"
#include "multiphysics_signoff.cpp"
using namespace evo;
static int fails = 0;
#define CHECK(c, ...) do { if (!(c)) { fails++; std::printf("FAIL %s:%d  ", __FILE__, __LINE__); std::printf(__VA_ARGS__); std::printf("\n"); } } while (0)

static void test_strash_and_rollback() {
    std::mt19937_64 rng(12345);
    Aig g;
    std::vector<int> lits;
    for (int i = 0; i < 64; i++) lits.push_back(g.new_input());
    std::map<std::pair<int,int>, int> model;           // (a,b) -> lit for nodes created after the checkpoint
    for (int round = 0; round < 200; round++) {
        int mark = g.checkpoint();
        int tc = g.tcount; auto snap_tab = g.tab; size_t tabsz = g.tab.size();
        std::vector<int> mine;
        int n = 1 + (int)(rng() % 400);
        for (int i = 0; i < n; i++) {
            int a = lits[rng() % lits.size()] ^ (int)(rng() & 1), b = lits[rng() % lits.size()] ^ (int)(rng() & 1);
            int r = g.AND(a, b); mine.push_back(r);
            int r2 = g.AND(b, a);
            CHECK(r == r2, "strash must be symmetric");
            if (r > 1 && (rng() % 3 == 0)) lits.push_back(r);
        }
        if (round % 2 == 0) {                          // roll back: table must be bit-identical to the snapshot (when it did not grow)
            g.rollback(mark);
            CHECK(g.size() == mark, "size after rollback");
            if (g.tab.size() == tabsz) CHECK(g.tab == snap_tab, "LIFO rollback must restore the exact probe table");
            CHECK((int)g.tcount == tc, "tcount restored");
            std::vector<int> keep; for (int l : lits) if ((l >> 1) < mark) keep.push_back(l); lits.swap(keep);
        }
    }
    // every AND is found again through the table and no duplicates exist
    std::map<std::pair<int,int>, int> seen;
    for (int v = 1; v < g.size(); v++) if (g.is_and(v)) {
        auto k = std::make_pair(g.f0[v], g.f1[v]);
        CHECK(!seen.count(k), "duplicate AND node %d", v); seen[k] = v;
        CHECK(g.AND(g.f0[v], g.f1[v]) == v * 2, "lookup of existing node %d", v);
    }
    std::printf("strash/rollback test: %d nodes, table %zu slots\n", g.size(), g.tab.size());
}

static void test_memory(int N) {
    Aig g; g.reserve((size_t)N + 1000);
    std::vector<int> pi; for (int i = 0; i < 1000; i++) pi.push_back(g.new_input());
    std::mt19937_64 rng(7);
    std::vector<int> all = pi;
    while (g.size() < N) {
        int a = all[rng() % all.size()] ^ (int)(rng() & 1), b = all[(all.size() > 4000 ? all.size() - 4000 + rng() % 4000 : rng() % all.size())] ^ (int)(rng() & 1);
        int r = g.AND(a, b); if (r > 1) all.push_back(r);
    }
    g.compact();
    double bpn = g.bytes_per_node();
    std::printf("memory: %d nodes -> %.2f bytes/node (f0+f1 8.00, strash table %.2f)  [limit 16.00]\n", g.size(), bpn, (g.tab.capacity() * 4.0) / g.size());
    CHECK(bpn <= 16.0, "bytes per node %.2f exceeds 16", bpn);
    int last = g.size() - 1;
    g.release_strash();
    CHECK(g.mem_bytes() == (size_t)g.size() * 8, "frozen graph uses exactly two fanins per node");
    CHECK(g.AND(g.f0[last], g.f1[last]) == last * 2 && g.size() == last + 1,
          "rebuilding the strash index preserves literal identity");
}


// ---- structural choices: builder soundness (members really equal their representative), acyclic class order, deterministic output
static void test_choices() {
    std::mt19937_64 rng(99);
    Aig A; std::vector<int> lits;
    for (int i = 0; i < 24; i++) lits.push_back(A.new_input());
    for (int i = 0; i < 3000; i++) {
        int a = lits[rng() % lits.size()] ^ (int)(rng() & 1), b = lits[rng() % lits.size()] ^ (int)(rng() & 1);
        int r = A.AND(a, b); if (r > 1) lits.push_back(r);
    }
    for (int i = 0; i < 32; i++) A.outs.push_back(lits[lits.size() - 1 - i * 7] ^ (int)(i & 1));
    Aig B = balance(A);
    Aig C = rewrite(A, 4, 8, true, false);
    std::vector<const Aig*> vs{&A, &B, &C};
    ChoiceNet net1, net2;
    build_choice(vs, nullptr, 4, 3000, 1 << 30, net1);
    build_choice(vs, nullptr, 4, 3000, 1 << 30, net2);
    CHECK(net1.mrep == net2.mrep && net1.mmem == net2.mmem && net1.mph == net2.mph && net1.g.f0 == net2.g.f0 && net1.g.f1 == net2.g.f1,
          "choice builder must be deterministic");
    // soundness: 64 fresh random patterns; function(member) == function(rep) ^ phase for every recorded member
    const Aig& G = net1.g;
    std::vector<uint64_t> val(G.size(), 0);
    for (int i = 0; i < G.ni; i++) val[1 + i] = rng();
    for (int v = 1 + G.ni; v < G.size(); v++)
        if (G.is_and(v)) val[v] = ((val[G.f0[v] >> 1] ^ ((G.f0[v] & 1) ? ~0ull : 0)) & (val[G.f1[v] >> 1] ^ ((G.f1[v] & 1) ? ~0ull : 0)));
    int bad = 0;
    for (size_t i = 0; i < net1.mrep.size(); i++) bad += val[net1.mmem[i]] != (val[net1.mrep[i]] ^ (net1.mph[i] ? ~0ull : 0));
    CHECK(bad == 0, "%d choice members differ from their representative", bad);
    // class order: every fanin of a representative AND of every alive member precedes the representative; members never appear in the order
    ChoiceMembers cm = choice_csr(G.size(), net1.mrep.data(), net1.mmem.data(), net1.mph.data(), (int)net1.mrep.size());
    std::vector<int> order; std::vector<uint8_t> is_member;
    int rc = choice_prepare(G, cm, order, is_member);
    CHECK(rc == 0, "choice_prepare failed (cycle)");
    std::vector<int> pos(G.size(), -1);
    for (size_t i = 0; i < order.size(); i++) pos[order[i]] = (int)i;
    int viol = 0;
    for (int v : order) {
        CHECK(!is_member[v], "member in order");
        auto chk = [&](int sv) { for (int l : {G.f0[sv], G.f1[sv]}) { int d = l >> 1; if (G.is_and(d)) viol += (pos[d] < 0 || pos[d] >= pos[v]); } };
        chk(v);
        for (int k = cm.start[v]; k < cm.start[v + 1]; k++) if (cm.alive[k]) chk(cm.mem[k]);
    }
    CHECK(viol == 0, "%d order violations", viol);
    std::printf("choices: %d nodes in -> %d graph, %zu members (all proven), %ld SAT calls, class order OK (%zu reps)\n",
                (int)net1.st.nodes_in, G.size(), net1.mrep.size(), net1.st.sat_calls, order.size());
}

// ---- ODC pruning: soundness on random redundant logic (proved by SAT sweeping), determinism, and that it actually removes nodes
static void test_odc() {
    std::mt19937_64 rng(2024);
    long total_saved = 0;
    for (int trial = 0; trial < 6; trial++) {
        Aig A; std::vector<int> lits;
        for (int i = 0; i < 14; i++) lits.push_back(A.new_input());
        for (int i = 0; i < 600; i++) {                     // locally redundant structure: reconvergence over a small recent window
            int span = std::min<int>(lits.size(), 12);
            int a = lits[lits.size() - 1 - rng() % span] ^ (int)(rng() & 1), b = lits[lits.size() - 1 - rng() % span] ^ (int)(rng() & 1);
            int r = A.AND(a, b); if (r > 1) lits.push_back(r);
        }
        for (int i = 0; i < 10; i++) A.outs.push_back(lits[lits.size() - 1 - i * 5]);
        OdcStats st; Aig B = odc_prune(A, &st);
        OdcStats st2; Aig B2 = odc_prune(A, &st2);
        CHECK(B.f0 == B2.f0 && B.f1 == B2.f1 && B.outs == B2.outs, "ODC pass must be deterministic");
        std::vector<int> cex; long stats[2] = {0, 0};
        int r = cec(A, B, 200000, cex, stats);
        CHECK(r == 1, "ODC result not equivalent (trial %d, replaced %ld)", trial, st.replaced);
        total_saved += A.num_ands_all() - B.num_ands_all();
    }
    CHECK(total_saved > 0, "ODC pruning found nothing on redundant random logic");
    std::printf("odc: 6 random redundant networks proven equivalent, %ld AND nodes removed\n", total_saved);
}

// ---- bridge: template stamping and the carry-save array multiplier generator (functional check against 64-bit integer multiplication)
static std::vector<uint64_t> sim_all(const Aig& g, const std::vector<uint64_t>& in) {
    std::vector<uint64_t> v(g.size(), 0);
    for (int i = 0; i < g.ni; i++) v[1 + i] = in[i];
    for (int x = 1 + g.ni; x < g.size(); x++)
        if (g.is_and(x)) v[x] = (v[g.f0[x] >> 1] ^ ((g.f0[x] & 1) ? ~0ull : 0)) & (v[g.f1[x] >> 1] ^ ((g.f1[x] & 1) ? ~0ull : 0));
    return v;
}
static uint64_t lit_val(const std::vector<uint64_t>& v, int l) { return v[l >> 1] ^ ((l & 1) ? ~0ull : 0); }
static void test_bridge() {
    const int n = 12, R = 5;
    std::mt19937_64 rng(5);
    // 64 random (a, b) pairs, one per bit lane
    std::vector<uint64_t> A(n, 0), B(n, 0); uint64_t av[64], bv[64];
    for (int k = 0; k < 64; k++) { av[k] = rng() & ((1u << n) - 1); bv[k] = rng() & ((1u << n) - 1); for (int j = 0; j < n; j++) { A[j] |= ((av[k] >> j) & 1) << k; B[j] |= ((bv[k] >> j) & 1) << k; } }
    std::vector<uint64_t> S(n, 0), C(n, 0), P(2 * n, 0);
    for (int r0 = 0; r0 < n; r0 += R) {
        int r1 = std::min(n, r0 + R);
        Aig g = gen_csa_block(n, r0, r1, 0);
        std::vector<uint64_t> in; for (int j = 0; j < n; j++) in.push_back(A[j]); for (int i = r0; i < r1; i++) in.push_back(B[i]);
        if (r0 > 0) { for (int j = 0; j < n; j++) in.push_back(S[j]); for (int j = 0; j < n; j++) in.push_back(C[j]); }
        auto v = sim_all(g, in); size_t o = 0;
        for (int i = std::max(r0, 1); i < r1; i++) P[i - 1] = lit_val(v, g.outs[o++]);
        for (int j = 0; j < n; j++) S[j] = lit_val(v, g.outs[o++]);
        for (int j = 0; j < n; j++) C[j] = lit_val(v, g.outs[o++]);
    }
    { Aig g = gen_csa_block(n, 0, 0, 1); std::vector<uint64_t> in(S); in.insert(in.end(), C.begin(), C.end());
      auto v = sim_all(g, in); P[n - 1] = lit_val(v, g.outs[0]); for (int k = 0; k < n; k++) P[n + k] = lit_val(v, g.outs[1 + k]); }
    int bad = 0;
    for (int k = 0; k < 64; k++) { uint64_t p = 0; for (int i = 0; i < 2 * n; i++) p |= ((P[i] >> k) & 1) << i; bad += p != av[k] * bv[k]; }
    CHECK(bad == 0, "CSA blocks composed != a*b on %d of 64 vectors", bad);
    // stamping: two copies of one block with different input wiring inside one arena compute the same function of their own inputs
    Aig t = gen_csa_block(n, 0, 3, 0);
    Aig dst; std::vector<int> pi; for (int i = 0; i < 2 * (int)t.ni; i++) pi.push_back(dst.new_input());
    std::vector<int> in1(pi.begin(), pi.begin() + t.ni), in2(pi.begin() + t.ni, pi.end()), o1(t.outs.size()), o2(t.outs.size()); int rg1[2], rg2[2];
    stamp_template(dst, t, in1.data(), o1.data(), rg1); stamp_template(dst, t, in2.data(), o2.data(), rg2);
    std::vector<uint64_t> in; for (int i = 0; i < 2 * t.ni; i++) in.push_back(rng());
    std::vector<uint64_t> in_a(in.begin(), in.begin() + t.ni), in_b(in.begin() + t.ni, in.end());
    auto vd = sim_all(dst, in), va = sim_all(t, in_a), vb = sim_all(t, in_b);
    int sbad = 0; for (size_t i = 0; i < t.outs.size(); i++) sbad += lit_val(vd, o1[i]) != lit_val(va, t.outs[i]) || lit_val(vd, o2[i]) != lit_val(vb, t.outs[i]);
    CHECK(sbad == 0, "stamped template outputs differ");
    uint64_t s1[2], s2[2]; Aig t2 = gen_csa_block(n, 0, 3, 0); aig_signature(t, s1); aig_signature(t2, s2);
    CHECK(s1[0] == s2[0] && s1[1] == s2[1], "signature must be a pure function of the structure");
    std::printf("bridge: 12-bit CSA array multiplier blocks == a*b (64 vectors), template stamping exact, signatures stable\n");
}


// ---------------------------------------------------------------------------------------------------- v12 tests
static void test_sha_and_store() {
    uint8_t d[32]; Sha256::of("abc", 3, d);
    CHECK(Sha256::hex(d) == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", "sha256(abc)");
    Sha256 s; for (int i = 0; i < 1000000; i++) s.put((uint8_t)'a'); s.final(d);
    CHECK(Sha256::hex(d) == "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0", "sha256(1M a)");
    const auto directory = std::filesystem::temp_directory_path();
    const auto store_path = (directory / "evo_selftest.evt").string();
    const auto crash_path = (directory / "evo_selftest_crash.evt").string();
    const char* path = store_path.c_str(); TileStore ts; std::string err;
    CHECK(ts.create(path, &err), "create: %s", err.c_str());
    size_t r0 = current_rss_bytes();
    std::vector<std::thread> th;
    for (int t = 0; t < 4; t++) th.emplace_back([&, t] { for (int i = 0; i < 6; i++) { TileStore::Writer w; size_t n = (size_t)8 << 20; if (!ts.begin(TK_MAPPED, t * 100 + i, n, w)) std::abort(); for (size_t k = 0; k < n; k += 4096) w.data[k] = (uint8_t)(k / 4096 + i + t); ts.commit(w); } });
    for (auto& x : th) x.join();
    size_t grown = current_rss_bytes() > r0 ? current_rss_bytes() - r0 : 0;
    CHECK(ts.count() == 24, "24 records, got %zu", ts.count());
    CHECK(grown < ((size_t)48 << 20), "RSS grew %zu MB while writing 192 MB through mmap (eviction broken)", grown >> 20);
    ts.put(TK_BLOB, 7, "hello", 5);
    ts.close();
    TileStore rd; CHECK(rd.open_existing(path, false, &err), "reopen: %s", err.c_str());
    CHECK(rd.count() == 25 && rd.verify(TK_MAPPED, 203) && rd.verify(TK_BLOB, 7), "reopen/verify");
    TileStore::Reader r; CHECK(rd.map(TK_BLOB, 7, r) && r.size == 5 && !std::memcmp(r.data, "hello", 5), "blob read"); rd.release(r);
    const auto entries = rd.index();
    const auto blob = std::find_if(entries.begin(), entries.end(), [](const auto& entry) {
        return entry.kind == TK_BLOB && entry.id == 7;
    });
    rd.close();
    // crash recovery: a store whose index/footer was never written is rebuilt by scanning the record headers
    { TileStore c; c.create(crash_path); c.put(TK_BLOB, 1, "aa", 2); c.put(TK_BLOB, 2, "bbb", 3); c.close();
      const auto size = std::filesystem::file_size(crash_path);
      std::filesystem::resize_file(crash_path, size - (sizeof(TileIndexEnt) * 2 + 32));
      TileStore q; CHECK(q.open_existing(crash_path, false, &err) && q.count() == 2 && q.verify(TK_BLOB, 2), "crash recovery scan"); }
    // corruption is detected
    CHECK(blob != entries.end(), "find corruption-test payload");
    if (blob != entries.end()) {
        std::fstream file(path, std::ios::in | std::ios::out | std::ios::binary);
        file.seekg(blob->off + 3);
        const int byte = file.get();
        file.seekp(blob->off + 3);
        file.put(static_cast<char>(byte ^ 0xFF));
        file.close();
        TileStore q;
        CHECK(q.open_existing(path, false, &err) && !q.verify(TK_BLOB, 7),
              "flipped byte must fail SHA-256 verification");
    }
    ScratchArena& A = tls_arena(); for (int k = 0; k < 3; k++) { for (int i = 0; i < 500; i++) A.alloc(20000); A.reset(); }
    CHECK(A.grows <= 2, "arena must be recycled, grew %llu times", (unsigned long long)A.grows);
    std::printf("tile store: 24 x 8 MB mmap records, resident growth %zu MB, SHA-256 verified, crash-recovery scan, corruption detected, arena recycled\n", grown >> 20);
}

static void test_simd_parity() {
    std::mt19937_64 R(7); long bad = 0;
    for (int it = 0; it < 3000; it++) {
        size_t n = 1 + R() % 41; std::vector<uint64_t> a(n), b(n), f(n), o1(n), o2(n); std::vector<uint8_t> fl(n + 4);
        for (size_t i = 0; i < n; i++) { a[i] = R(); b[i] = R(); f[i] = simd::fullm(1 + R() % 6); fl[i] = R() & 7; }
        simd::tt_and_pol(n, a.data(), b.data(), f.data(), fl.data(), o1.data()); simd::tt_and_pol_ref(n, a.data(), b.data(), f.data(), fl.data(), o2.data()); if (o1 != o2) bad++;
    }
    for (int it = 0; it < 20000; it++) {
        size_t n = 1 + R() % 11; std::vector<uint64_t> t(n); std::vector<uint8_t> m(n); std::vector<uint32_t> s1(n);
        for (size_t i = 0; i < n; i++) { m[i] = 1 + R() % 6; t[i] = R(); if (R() % 3 == 0) t[i] &= R(); }
        simd::npn_sig_batch(n, t.data(), m.data(), s1.data()); for (size_t i = 0; i < n; i++) if (s1[i] != simd::npn_sig_ref(t[i], m[i])) bad++;
        int mm = 2 + R() % 5; uint64_t f0 = R() & simd::fullm(mm), g = f0; int v = R() % mm; { uint64_t x = g & simd::VPX[v], y = g & ~simd::VPX[v] & simd::fullm(mm); int sh = 1 << v; g = (x >> sh) | (y << sh); } if (R() & 1) g ^= simd::fullm(mm);
        if (simd::npn_sig_ref(f0, mm) != simd::npn_sig_ref(g, mm)) bad++;       // NPN invariance
    }
    TTable T; T.n1 = 7; T.n2 = 7; T.x1 = {0.01, 0.05, 0.1, 0.3, 0.8, 1.5, 3.0}; T.x2 = {0.001, 0.005, 0.01, 0.05, 0.1, 0.3, 0.7}; T.v.resize(49); for (auto& e : T.v) e = (double)(R() % 100000) / 1000.0;
    for (int it = 0; it < 5000; it++) {
        size_t n = 1 + R() % 13; std::vector<simd::NldmReq> q(n); std::vector<double> o(n);
        for (auto& r : q) r = {T.x1.data(), 7, T.x2.data(), 7, T.v.data(), (double)(R() % 4000) / 1000.0 - 0.2, (double)(R() % 900) / 1000.0 - 0.05};
        simd::nldm_batch(n, q.data(), o.data());
        for (size_t i = 0; i < n; i++) { double ref = tlookup(T, q[i].x, q[i].y); if (std::memcmp(&ref, &o[i], 8)) bad++; }          // identical to the STA's own scalar lookup
    }
    CHECK(bad == 0, "%ld SIMD/scalar mismatches (%s build)", bad, simd::name());
    std::printf("simd: %s kernels bit-identical to scalar (tt_and_pol, npn_sig + NPN invariance, NLDM batch vs sta tlookup)\n", simd::name());
}

static void test_activity() {
    Aig g; int a = g.new_input(), b = g.new_input(); int y = g.AND(a, b); g.outs.push_back(y);
    std::vector<float> al; compute_activity(g, 200, 0.5, 2, 99, al);
    CHECK(std::fabs(al[1] - 0.5) < 0.03 && std::fabs(al[3] - 0.375) < 0.03, "activity of inputs / AND2 at beta 0.5: %.3f %.3f (want 0.5 / 0.375)", al[1], al[3]);
    compute_activity(g, 200, 0.1, 2, 99, al);
    CHECK(al[1] < 0.15 && al[3] < al[1] + 0.01, "activity must follow the input toggle probability (%.3f, %.3f)", al[1], al[3]);
    std::printf("activity: AND2 toggle %.3f (analytic 0.375 at beta 0.5)\n", al[3]);
}

static void test_boundary_miter() {
    auto mk = [&](int variant) {                      // 3 chained instances of module 1 (2 in, 2 out) + 1 of module 2 (2 in, 1 out)
        TopDesign T; T.inst_module = {1, 1, 1, 2}; int nets = 0; auto F = [&]() { return (int32_t)nets++; };
        std::vector<int32_t> pis; if (variant == 0) for (int i = 0; i < 2; i++) pis.push_back(F());
        std::vector<int32_t> prev; for (size_t i = 0; i < 3; i++) {
            T.inst_off.push_back((uint32_t)T.pnets.size());
            for (int p = 0; p < 2; p++) { if (i == 0) { int32_t n = variant == 0 ? pis[p] : F(); if (variant) pis.push_back(n); T.pnets.push_back(n); } else T.pnets.push_back(prev[p]); }
            std::vector<int32_t> o = {F(), F()}; for (int32_t x : o) T.pnets.push_back(x); prev = o;
        }
        T.inst_off.push_back((uint32_t)T.pnets.size()); T.pnets.push_back(prev[0]); T.pnets.push_back(prev[1]); int32_t y = F(); T.pnets.push_back(y);
        T.n_nets = nets; T.pi_nets = pis; T.po_nets = {y}; T.po_out_delay = {0}; T.po_load = {0.01}; T.ports[1] = {2, 2}; T.ports[2] = {2, 1}; return T;
    };
    TopDesign G = mk(0), I = mk(1); std::unordered_map<uint64_t, int> ok = {{1, 1}, {2, 1}};
    MiterResult r = boundary_miter(G, I, ok); CHECK(r.verdict == 1 && r.mismatches == 0, "equivalent wiring with different net numbering must pass (%s)", r.detail.c_str());
    TopDesign Bad = I; std::swap(Bad.pnets[Bad.inst_off[1]], Bad.pnets[Bad.inst_off[1] + 1]);
    r = boundary_miter(G, Bad, ok); CHECK(r.verdict == 0 && r.mismatches > 0, "swapped connection must be caught");
    std::unordered_map<uint64_t, int> notproved = {{1, 1}, {2, 0}};
    r = boundary_miter(G, I, notproved); CHECK(r.verdict != 1, "a module without an EQUIVALENT certificate must block the top-level proof");
    TopDesign Mw = I; Mw.inst_module[2] = 2; r = boundary_miter(G, Mw, ok); CHECK(r.verdict != 1, "different module instantiated");
    Ser s; ser_top(s, G); std::vector<uint8_t> buf(s.n); Ser s2; s2.p = buf.data(); ser_top(s2, G); TopDesign G2; CHECK(des_top(buf.data(), buf.size(), G2) && boundary_miter(G, G2, ok).verdict == 1, "top-design serialisation roundtrip");
    std::printf("hierarchical LEC boundary miter: equal wiring proved, swapped wire / unproven module / wrong module rejected\n");
}

static void test_pools() {
    ChunkPool<int> p; for (int i = 0; i < 200000; i++) p.push_back(i * 3);
    bool ok = p.size() == 200000; for (int i = 0; i < 200000; i += 777) ok &= p[i] == i * 3;
    PoolStore<int> s; s.init(10); std::vector<int> a = {1, 2, 3}; s.set(4, a); s.set(2, {9}); ok &= s[4].size() == 3 && s[4][2] == 3 && s[2].front() == 9 && s[0].empty();
    CHECK(ok, "chunk pools");
}


// ---- v14: 64-bit GlobalNetId (boundary stitching only) and macro-tile composition
static void test_global_id_and_macro() {
    // encode / decode at and beyond the 32-bit limit
    CHECK(make_global_net_id(0, 0) == 0 && make_global_net_id(1, 0) == (1ull << 32) && make_global_net_id(0, 0xFFFFFFFFu) == 0xFFFFFFFFull, "gid basic values");
    CHECK(gid_tile(make_global_net_id(0xFFFFFFFEu, 0xFFFFFFFFu)) == 0xFFFFFFFEu && gid_local(make_global_net_id(0xFFFFFFFEu, 0xFFFFFFFFu)) == 0xFFFFFFFFu, "gid limits");
    std::mt19937_64 rng(7); long bad = 0;
    for (int i = 0; i < 200000; i++) { uint32_t t = (uint32_t)rng(), l = (uint32_t)rng(); GlobalNetId g = make_global_net_id(t, l); if (gid_tile(g) != t || gid_local(g) != l) bad++; }
    CHECK(bad == 0, "gid round trip failures: %ld", bad);
    // a 6e9-net design: 1.5M tiles x 4000 ports; net n -> (n / 4000, n % 4000): ids above 2^32, strictly increasing, nothing truncated
    uint64_t prev = 0; bool first = true, mono = true; long above = 0;
    for (uint64_t n = 0; n < 6000000000ull; n += 99999989ull) { GlobalNetId g = make_global_net_id((uint32_t)(n / 4000), (uint32_t)(n % 4000)); if (!first && g <= prev) mono = false; first = false; prev = g;
        if (g > 0xFFFFFFFFull) above++; if (gid_tile(g) != (uint32_t)(n / 4000) || gid_local(g) != (uint32_t)(n % 4000)) bad++; }
    CHECK(mono && bad == 0 && above > 50, "6e9-net id space (monotone %d, bad %ld, above 2^32: %ld)", (int)mono, bad, above);
    // stitched top built from GlobalNetIds: variant 0 and variant 1 number the nets differently but describe the same connectivity
    std::vector<uint64_t> ids = {11, 22, 11, 33}; std::vector<int> ni = {6, 4, 5, 3}, no = {3, 4, 2, 2}; TopDesign A, B; std::string e;
    CHECK(mk_seq_top(ids, ni, no, 0, A, &e) && mk_seq_top(ids, ni, no, 1, B, &e), "mk_seq_top: %s", e.c_str());
    CHECK(A.n_nets == 6 + 3 + 4 + 2 + 2 && A.n_nets == B.n_nets && A.pi_nets.size() == 6 && A.po_nets.size() == 2, "top sizes");
    bool rev = true; for (size_t i = 0; i < A.pnets.size(); i++) if (A.pnets[i] + B.pnets[i] != A.n_nets - 1) rev = false;
    CHECK(rev, "variant 1 must be the reversed numbering of variant 0");
    CHECK(A.pnets[A.inst_off[1] + 0] == A.pnets[A.inst_off[0] + ni[0] + 0] && A.pnets[A.inst_off[1] + 3] == A.pnets[A.inst_off[0] + ni[0] + (3 % 3)], "input p of instance 1 <- output (p mod no) of instance 0");
    CHECK(A.pnets[A.inst_off[2] + 4] == A.pnets[A.inst_off[1] + ni[1] + (4 % 4)], "wrap rule at instance 2");
    TopDesign C; std::vector<uint64_t> big(1, 5); std::vector<int> bni = {4}, bno = {0x7FFFFFFF}; CHECK(!mk_seq_top(big, bni, bno, 0, C, &e), "more than 2^31 dense nets must be rejected, not wrapped");
    // ILM composition of two hand-built shells: in port -> cell -> flop -> out port
    auto shell = [&]() { IlmShell s; TNl& n = s.nl; n.nnets = 5; n.nc = 1; n.nff = 1; n.type = {0}; n.in = {2, 0, 0, 0, 0, 0}; n.out = {3}; n.fftype = {1}; n.ffq = {4}; n.ffd = {3}; n.in_ids = {2}; n.in_delay = {0.0}; n.in_slew = {0.05};
        n.out_ids = {4}; n.out_delay = {0.0}; n.out_load = {0.01}; n.net_extra.assign(5, 0.0); n.net_extra[2] = 0.002; n.alpha.assign(5, 0.1f); s.type = {0}; s.cell_orig = {7}; s.pseudo_in_net.assign(5, 0);
        s.in_port_cap = {0.004}; s.n_in_ports = 1; s.n_out_ports = 1; s.cells_full = 10; s.ffs_full = 3; s.cells_kept = 1; s.ffs_kept = 1; s.lump_area = 5; return s; };
    std::vector<IlmShell> M = {shell(), shell(), shell()}; IlmShell out;
    CHECK(compose_shells(M, out, &e), "compose: %s", e.c_str());
    CHECK(out.nl.nc == 3 && out.nl.nff == 3 && out.n_in_ports == 1 && out.n_out_ports == 1 && out.nl.in_ids.size() == 1 && out.nl.out_ids.size() == 1, "composed ports / cell counts");
    CHECK(out.nl.in[1 * 6] == out.nl.ffq[0] && out.nl.in[2 * 6] == out.nl.ffq[1], "member k+1 input is member k's flop output");
    CHECK(out.cells_full == 30 && out.ffs_full == 9 && out.lump_area == 15 && out.cell_orig[1] == 7 + 10 && out.cell_orig[2] == 7 + 20, "sums and cell_orig offsets");
    CHECK(out.nl.net_extra[out.nl.ffq[0]] == 0.002, "dropped-sink load of the consumer lands on the merged net");
    CHECK(out.nl.out_ids[0] == out.nl.ffq[2] && out.nl.alpha.size() == (size_t)out.nl.nnets && out.pseudo_in_net.size() == (size_t)out.nl.nnets, "composed vectors consistent");
}

static void test_defense_primitives() {
    std::uint8_t rows[24];
    evo_tmr_gates(rows);
    for (int word = 0; word < 8; ++word) {
        int values[11] = {word & 1, (word >> 1) & 1, word >> 2};
        for (int i = 0; i < 8; ++i) {
            const auto* row = rows + 3 * i;
            values[i + 3] = (row[0] >> (values[row[1]] + 2 * values[row[2]])) & 1;
        }
        CHECK(values[7] == (values[0] + values[1] + values[2] >= 2), "TMR vote for %d", word);
        CHECK(values[10] == (word != 0 && word != 7), "TMR error flag for %d", word);
    }
    const int offsets[] = {0, 0, 1, 3};
    const int sources[] = {0, 0, 1};
    std::uint64_t weight[] = {0, 1, 2};
    CHECK(evo_lock_reach(3, offsets, sources, weight) == 0 && weight[0] == 3 && weight[1] == 3,
          "logic-lock reachability weights");
    const std::uint64_t differences[] = {3, 0, 3, 2, 4, 0};
    int sites[2] = {};
    CHECK(evo_lock_select(3, 1, 2, 2, differences, sites) == 0 && sites[0] == 1 && sites[1] == 2,
          "lock selection covers independent output differences");
    const int d_fanout[] = {3, 0, 4, 1};
    int output_keys[3] = {}, d_keys[4] = {};
    CHECK(evo_lock_endpoints(2, 4, 4, 1, d_fanout, output_keys, d_keys) == 0 &&
          output_keys[0] == 1 && output_keys[1] == 2 && output_keys[2] == 3 &&
          d_keys[0] == 1 && d_keys[1] == -1 && d_keys[2] == 0 && d_keys[3] == 2,
          "lock boundary key allocation and uncovered D-pin ranking");
    std::uint64_t masks[7];
    const int checks = evo_fsm_parity(64, masks);
    CHECK(checks == 7, "64-bit Hamming parity width");
    bool seen[128] = {};
    for (int bit = 0; bit < 64; ++bit) {
        int column = 0;
        for (int p = 0; p < checks; ++p) column |= ((masks[p] >> bit) & 1) << p;
        CHECK(column && (column & (column - 1)) && !seen[column], "distinct data syndrome column");
        seen[column] = true;
    }
    CHECK(evo_wddl_and_pair() == 0x0e08, "WDDL AND with complementary OR rail");
    const double delays[] = {0.18, 0.21, 0.16, 0.20};
    CHECK(evo_set_min_delay(4, delays) == 0.16, "minimum characterized SET delay");
    std::printf("Batch C primitive checks complete\n");
}

static void test_cryo() {
    double deep[6], nitrogen[6], below_vt[6], power[3];
    CHECK(evo_cryo_model(4.2, 1.0, 0.50, 0.30, 1, deep) == 0, "4.2 K model");
    CHECK(evo_cryo_model(77.0, 1.0, 0.50, 0.30, 1, nitrogen) == 0, "77 K model");
    CHECK(evo_cryo_model(4.2, 1.0, 0.15, 0.30, 3, below_vt) == 0, "subthreshold model");
    CHECK(deep[0] > nitrogen[0] && deep[1] > nitrogen[1] && deep[5] < nitrogen[5], "cold PVT trends");
    CHECK(below_vt[2] > deep[2] && std::isfinite(below_vt[2]), "subthreshold delay must increase");
    CHECK(evo_cryo_model(4.2, 1.0, 0.10, 0.30, 1, deep) != 0, "reject unsupported supply");
    CHECK(evo_cryo_objective(0.50, 2.0, power) == 0 && power[0] == 62.5, "CV squared f coefficient");

    TLib lib;
    lib.tabs = {{1, 1, {0.0}, {0.0}, {0.025}}};
    lib.cells.resize(1);
    auto& cell = lib.cells[0];
    cell.nin = 1;
    cell.arc[0] = {0, true, {0, 0, -1, -1}};
    TNl net;
    net.nnets = 4;
    net.nc = 1;
    net.type = {0};
    net.in = {2, 0, 0, 0, 0, 0};
    net.out = {3};
    net.in_ids = {2};
    net.in_delay = {0};
    net.out_ids = {2, 3};
    net.out_delay = net.out_load = {0, 0};
    net.net_delay = {0, 0, 0, 0.020};
    evo_sta_cryo_wire(&net, 1.0, 0.5);
    const int type = 0;
    double edges[8], wns;
    CHECK(evo_sta_pulse_edges(&lib, &net, &type, 1, 0, 0.050, 0, 2, net.out_ids.data(), edges, &wns) == 0,
          "pulse STA");
    CHECK(edges[0] == 0.0 && std::abs(edges[4] - 0.035) < 1e-9 && edges[4] == edges[7], "pulse arrivals with scaled wire");
}

static void test_multiphysics() {
    const double links[4] = {1.0, 1.0, 1.0, 2.0};
    const double load[1] = {2.0}, trace[2] = {2.0, 6.0}, heat[1] = {3.0};
    double dc[1], peak[1], rise[1];
    const int rc = evo_multiphysics(1, 1, 1, 2, links, links, 2.0, load, trace, heat, dc, peak, rise);
    CHECK(rc == 0 && std::abs(dc[0] - 1.0) < 1e-10, "static one-tile ohmic drop");
    CHECK(std::abs(peak[0] - 2.0) < 1e-10, "implicit RC transient analytical result");
    CHECK(std::abs(rise[0] - 1.5) < 1e-10, "one-tile steady-state thermal rise");
}

int main(int argc, char** argv) {
    test_strash_and_rollback();
    test_choices();
    test_odc();
    test_bridge();
    test_sha_and_store();
    test_pools();
    test_simd_parity();
    test_activity();
    test_boundary_miter();
    test_global_id_and_macro();
    test_defense_primitives();
    test_cryo();
    test_multiphysics();
    test_memory(1000000);
    test_memory(argc > 1 ? std::atoi(argv[1]) : 10000000);
    std::printf(fails ? "SELFTEST FAILED (%d)\n" : "SELFTEST OK\n", fails);
    return fails ? 1 : 0;
}
