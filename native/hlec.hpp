// hlec.hpp -- hierarchical cut-point logic equivalence checking (v12).
//
// Monolithic SAT-LEC cannot reach 100M+ gates, so equivalence is proved in two levels (the classic cut-point / assume-guarantee argument):
//   1. MODULE LEVEL   every unique tile is proved ONCE: golden AIG  ==  mapped (and sized) netlist, by the in-house C++ SAT-sweeper (cec; matched
//                     registers, latch next-state functions are compared like outputs).  The verdict is stored as a content-addressed certificate
//                     keyed by sha256(structural hash of the spec || structural hash of the implementation || hash of the Liberty library ||
//                     tool tag); identical (spec, impl, library) triples are never proved twice (dedup / re-runs hit the cache; persisted in the tile store).
//   2. BOUNDARY LEVEL every module port is a formal cut point: instance outputs become free variables SHARED by the golden and the implementation
//                     hierarchy, and a miter is built over only the cut variables and the inter-module wiring (the proven internal cones are stripped).
//                     Wiring that is structurally identical hashes to the same literal, so the miter is constant 0; any residual pair goes to the SAT
//                     engine, which also returns a counterexample.  Sound because (1) says module_impl == module_spec as functions of their ports.
// What a "certificate" is: an attestation by THIS prover (verdict + stats + the three hashes + a digest), not an independently checkable
// proof object (no DRAT/LRAT is emitted).  Trust therefore rests on the prover (tested with mutants / injected faults), as for any EDA LEC.
#pragma once
#include <cstdint>
#include <map>
#include <mutex>
#include <string>
#include <unordered_map>
#include <vector>
#include "aig.hpp"
#include "ilm.hpp"
#include "sta.hpp"
#include "tile_store.hpp"

namespace evo {

struct Certificate {
    uint8_t spec[32], impl[32], lib[32], key[32], digest[32];
    int32_t verdict;                       // 1 equivalent, 0 different, 2 unknown (conflict limit)
    int32_t pad;
    int64_t sat_checks, sat_calls; uint64_t conflict_limit; double seconds;
};

struct CertCache {
    std::mutex mu; std::unordered_map<std::string, Certificate> map; long hits = 0, misses = 0; TileStore* store = nullptr;
};

void hash_aig(const Aig& g, uint8_t out[32]);
void hash_mapped(const TNl& N, const std::vector<int>& type, uint8_t out[32]);
void cert_key(const uint8_t spec[32], const uint8_t impl[32], const uint8_t lib[32], uint8_t out[32]);
// prove spec == mapped netlist (cell_tt: truth table per TLib cell). Uses / fills the cache.
Certificate prove_tile(const TLib& L, const uint64_t* cell_tt, const Aig& spec, const TNl& nl, const std::vector<int>& type, const uint8_t lib_hash[32],
                       long conflict_limit, CertCache& cache, bool* hit);

struct MiterResult {
    int verdict = 1;                       // 1 equivalent, 0 different, 2 error / unknown
    long pairs = 0, mismatches = 0, cut_vars = 0; long first_inst = -1, first_port = -1;
    long sat_calls = 0;
    std::string detail;
};
// golden vs implementation top-level hierarchy; modules_proved: module id -> verdict of its tile certificate
MiterResult boundary_miter(const TopDesign& G, const TopDesign& I, const std::unordered_map<uint64_t, int>& modules_proved);

}  // namespace evo
