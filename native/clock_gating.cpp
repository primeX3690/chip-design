// Group proven feedback muxes by their root clock and active enable.
#include <algorithm>
#include <array>
#include <vector>

extern "C" void evo_clock_banks(int n, const int* rows, int* banks) {
    // Clock, enable, polarity, original row. A protected or incompatible flop is omitted by the caller.
    std::vector<std::array<int, 4>> ordered;
    ordered.reserve(n);
    for (int i = 0; i < n; ++i) {
        ordered.push_back({rows[3*i], rows[3*i+1], rows[3*i+2], i});
        banks[i] = -1;
    }
    std::sort(ordered.begin(), ordered.end());
    for (int i = 0; i < n;) {
        int end = i + 1;
        while (end < n && std::equal(ordered[i].begin(), ordered[i].begin()+3, ordered[end].begin())) ++end;
        if (end-i >= 4) for (int j = i; j < end; ++j) banks[ordered[j][3]] = ordered[i][3];
        i = end;
    }
    ordered.clear();
    ordered.shrink_to_fit();
}
