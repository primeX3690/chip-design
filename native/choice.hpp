// choice.hpp -- structural choice networks in C++17 (port of evohdl/eda/choices.py::build_choice_network).
//
// Several functionally identical AIG variants (raw / rewritten / balanced ...) are merged into ONE graph.  Nodes that compute the same
// function (up to complement) in different variants are found by bit-parallel simulation signatures and PROVED equal with the windowed SAT
// engine of fraig.hpp; the representative is the node the rest of the network uses, the alternative implementations ("members") stay in the
// graph as dangling nodes.  The class-aware mapper (map.hpp) then matches the cuts of ALL members of a class.
//
// Scale: no node-count cap.  Per node it keeps one 512-bit signature during construction (64 B, freed afterwards), the class table is a hash
// map used for LOOKUP only (never iterated), candidates per class are capped at 4 and members per class at `max_members`, SAT cones are capped
// by `max_cone` (an oversized proof is UNKNOWN = not merged = sound).  The finished graph is the ordinary packed arena (13.7 B/node); the class
// links are sparse side tables (reps << nodes), so choices cost nothing per node.
// Soundness: a member is recorded only after a SAT proof (UNSAT) of equality with its representative.
// Determinism: simulation words come from the caller (Python passes the same Mersenne-Twister patterns as the reference) or from a fixed
// xorshift stream; all tie-breaks are by node index / insertion order.
#pragma once
#include <unordered_map>
#include <vector>
#include "fraig.hpp"

namespace evo {

struct ChoiceStats { long sat_calls = 0, merged = 0, unknown = 0, members = 0, nodes_in = 0; };

struct ChoiceNet {
    Aig g;                                       // merged graph; first variant defines the outputs
    std::vector<int> mrep, mmem, mph;            // member triples in insertion order: function(mem) = function(rep) ^ ph
    ChoiceStats st;
};

struct SigKey8 {
    uint64_t w[8];
    bool operator==(const SigKey8& o) const { return !memcmp(w, o.w, sizeof(w)); }
};
struct SigKey8Hash { size_t operator()(const SigKey8& s) const { uint64_t h = 0x9E3779B97F4A7C15ull; for (int i = 0; i < 8; i++) { h ^= s.w[i] + 0x9E3779B97F4A7C15ull + (h << 6) + (h >> 2); h *= 0xC2B2AE3D27D4EB4Full; } return (size_t)h; } };

// pats: ni * 8 words (input i = words [8i, 8i+8)) or nullptr for the built-in deterministic stream.
inline void build_choice(const std::vector<const Aig*>& vars, const uint64_t* pats, int max_members, long conflict_limit, int max_cone, ChoiceNet& out) {
    const Aig& first = *vars[0];
    const int ni = first.ni;
    Aig u;
    size_t tot = 0; for (auto* v : vars) tot += v->size();
    u.reserve(tot + 16);
    for (int i = 0; i < ni; i++) u.new_input();
    std::vector<int> outs_u;
    for (size_t k = 0; k < vars.size(); k++) {
        const Aig& s = *vars[k];
        std::vector<int> m(s.size(), 0);
        for (int i = 0; i < ni; i++) m[1 + i] = (1 + i) * 2;
        for (int v = 1; v < s.size(); v++) if (s.is_and(v)) m[v] = u.AND(m[s.f0[v] >> 1] ^ (s.f0[v] & 1), m[s.f1[v] >> 1] ^ (s.f1[v] & 1));
        if (k == 0) for (int o : s.outs) outs_u.push_back(m[o >> 1] ^ (o & 1));
    }
    out.st.nodes_in = u.size();
    // ---- simulation signatures, 8 x 64 bit per node
    const int W = 8;
    std::vector<uint64_t> V((size_t)u.size() * W, 0);
    uint64_t rng = 0x2545F4914F6CDD1Dull;
    for (int i = 0; i < ni; i++)
        for (int w = 0; w < W; w++) V[(size_t)(1 + i) * W + w] = pats ? pats[(size_t)i * W + w] : xorshift(rng);
    for (int v = 1 + ni; v < u.size(); v++) {
        if (!u.is_and(v)) continue;
        int a = u.f0[v], b = u.f1[v];
        const uint64_t* A = &V[(size_t)(a >> 1) * W]; const uint64_t* B = &V[(size_t)(b >> 1) * W]; uint64_t* O = &V[(size_t)v * W];
        uint64_t ma = (a & 1) ? ~0ull : 0, mb = (b & 1) ? ~0ull : 0;
        for (int w = 0; w < W; w++) O[w] = (A[w] ^ ma) & (B[w] ^ mb);
    }
    // ---- merge
    struct Rep { int lit; SigKey8 sig; };
    std::unordered_map<SigKey8, std::vector<Rep>, SigKey8Hash> reps;       // lookup / append only: never iterated
    auto sig_of = [&](int v) { SigKey8 s; memcpy(s.w, &V[(size_t)v * W], sizeof(s.w)); return s; };
    auto key_of = [&](const SigKey8& s) { SigKey8 k = s; if (s.w[0] & 1) for (int i = 0; i < 8; i++) k.w[i] = ~s.w[i]; return k; };
    { SigKey8 z; memset(z.w, 0, sizeof(z.w)); reps[z].push_back({0, z}); }
    Aig& N = out.g;
    N.reserve(u.size() / 2 + 16);
    std::vector<int> mp(u.size(), 0);
    for (int i = 0; i < ni; i++) mp[1 + i] = N.new_input();
    for (int i = 0; i < ni; i++) { SigKey8 s = sig_of(1 + i); reps[key_of(s)].push_back({mp[1 + i], s}); }
    std::vector<int> repl, mapv; std::vector<uint32_t> mark; uint32_t cur = 0;
    std::unordered_map<int, int> mcount;
    for (int v = 1 + ni; v < u.size(); v++) {
        if (!u.is_and(v)) continue;
        int a = u.f0[v], b = u.f1[v];
        int before = N.size();
        int lit = N.AND(mp[a >> 1] ^ (a & 1), mp[b >> 1] ^ (b & 1));
        bool fresh = (lit >> 1) >= before;
        SigKey8 sg = sig_of(v);
        auto& cands = reps[key_of(sg)];
        bool merged = false;
        size_t ncand = std::min<size_t>(cands.size(), 4);
        for (size_t ci = 0; ci < ncand; ci++) {
            int rl = cands[ci].lit; bool diff = !(sg == cands[ci].sig);
            int target = rl ^ (diff ? 1 : 0);
            if (lit == target) { merged = true; break; }
            if ((int)repl.size() < N.size()) { repl.resize(N.size() + 1024, -1); mapv.resize(N.size() + 1024, 0); mark.resize(N.size() + 1024, 0); }
            out.st.sat_calls++;
            int r = prove_equal(N, repl, lit, target, conflict_limit, max_cone, mapv, mark, cur);
            if (r == 1) {
                out.st.merged++; merged = true;
                int rv = target >> 1;
                if (fresh && N.is_and(rv) && mcount[rv] < max_members) {
                    mcount[rv]++;
                    out.mrep.push_back(rv); out.mmem.push_back(lit >> 1); out.mph.push_back((lit & 1) ^ (target & 1)); out.st.members++;
                }
                lit = target;
                break;
            }
            if (r == 2) out.st.unknown++;
        }
        mp[v] = lit;
        if (!merged) cands.push_back({lit, sg});
    }
    for (int o : outs_u) N.outs.push_back(mp[o >> 1] ^ (o & 1));
}

}  // namespace evo
