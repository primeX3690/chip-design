// Each row is a compatibility class assigned from cell semantics and resolved control nets.
#include <algorithm>
#include <utility>
#include <vector>

extern "C" void evo_mbff_banks(int n, const int* classes, int widths, int* banks) {
    std::vector<std::pair<int, int>> ordered;
    ordered.reserve(n);
    for (int i = 0; i < n; ++i) {
        ordered.emplace_back(classes[i], i);
        banks[i] = -1;
    }
    std::sort(ordered.begin(), ordered.end());
    for (int i = 0; i < n;) {
        int end = i + 1;
        while (end < n && ordered[i].first == ordered[end].first) ++end;
        while (i < end) {
            int width = (widths & 4) && end-i >= 4 ? 4 : (widths & 2) && end-i >= 2 ? 2 : 0;
            if (!width) break;
            for (int j = i; j < i+width; ++j) banks[ordered[j].second] = ordered[i].second;
            i += width;
        }
        i = end;
    }
    ordered.clear();
    ordered.shrink_to_fit();
}
