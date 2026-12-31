#include <algorithm>
#include <cstdint>
#include <vector>

namespace {
int lock_popcount(std::uint64_t value) {
    return __builtin_popcountll(value);
}
}

// Union endpoint sketches across a reverse topological traversal. A
// reconvergent path to the same endpoint contributes at most one bucket.
extern "C" int evo_lock_reach(int n, const int* offsets, const int* predecessors, std::uint64_t* endpoints) {
    for (int i = n - 1; i >= 0; --i) {
        for (int j = offsets[i]; j < offsets[i + 1]; ++j) {
            const int p = predecessors[j];
            if (p < 0 || p >= i) return 1;
            endpoints[p] |= endpoints[i];
        }
    }
    return 0;
}

// Each row records sampled endpoint differences caused by toggling one site.
// Under independent wrong key bits, observations with a single-site response
// are more useful than repeated responses at reconvergent sites. Prioritize
// primary-output coverage and use new state-cut coverage to break ties.
extern "C" int evo_lock_select(int rows, int primary_words, int words, int count,
                                const std::uint64_t* changes, int* selected) {
    if (count < 0 || count > rows || primary_words < 0 || primary_words > words || words <= 0) return 1;
    std::vector<std::uint64_t> covered(words, 0);
    std::vector<std::uint8_t> used(rows, 0);
    for (int i = 0; i < count; ++i) {
        int best = -1, best_primary = -1, best_state = -1;
        for (int row = 0; row < rows; ++row) {
            if (used[row]) continue;
            const auto* observed = changes + static_cast<size_t>(row) * words;
            int primary = 0, state = 0;
            for (int j = 0; j < primary_words; ++j) primary += lock_popcount(observed[j] & ~covered[j]);
            for (int j = primary_words; j < words; ++j) state += lock_popcount(observed[j] & ~covered[j]);
            if (primary > best_primary || (primary == best_primary && state > best_state)) {
                best = row;
                best_primary = primary;
                best_state = state;
            }
        }
        selected[i] = best;
        used[best] = 1;
        const auto* observed = changes + static_cast<size_t>(best) * words;
        for (int j = 0; j < words; ++j) covered[j] |= observed[j];
    }
    covered.clear(); covered.shrink_to_fit();
    used.clear(); used.shrink_to_fit();
    return 0;
}

// Allocate the unused key bits to primary output boundaries. These bits are
// independent of the raw combinational outputs under a shared-state cut.
// Give the highest fanout uncovered D cuts a separate data-pin lock.
extern "C" int evo_lock_endpoints(int outputs, int states, int key_bits, int internal_bits,
                                   const int* uncovered_d_fanout, int* output_bits, int* state_bits) {
    if (outputs < 1 || states < 0 || internal_bits < 0 || internal_bits >= key_bits) return 1;
    const int boundary_bits = key_bits - internal_bits;
    for (int i = 0; i < std::max(outputs, boundary_bits); ++i)
        output_bits[i] = internal_bits + i % boundary_bits;

    std::vector<int> sites;
    sites.reserve(states);
    for (int s = 0; s < states; ++s) {
        state_bits[s] = -1;
        if (uncovered_d_fanout[s] > 0) sites.push_back(s);
    }
    const int count = std::min(key_bits, static_cast<int>(sites.size()));
    std::partial_sort(sites.begin(), sites.begin() + count, sites.end(), [&](int a, int b) {
        if (uncovered_d_fanout[a] != uncovered_d_fanout[b]) return uncovered_d_fanout[a] > uncovered_d_fanout[b];
        return a < b;
    });
    for (int bit = 0; bit < count; ++bit) state_bits[sites[bit]] = bit;
    sites.clear(); sites.shrink_to_fit();
    return 0;
}
