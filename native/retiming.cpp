#include <algorithm>
#include <limits>
#include <vector>

// Leiserson-Saxe W/D constraints on a bounded flat retiming region.
extern "C" int evo_retime_plan(int n, int m, const int* edges, const double* delay, const unsigned char* fixed,
                              int* labels, double* period) {
    if (n < 1 || n > 128 || m < 0) return 1;
    constexpr int inf = std::numeric_limits<int>::max()/4;
    std::vector<int> weights(n*n, inf);
    std::vector<double> paths(n*n, 0.0);
    auto at = [n](int u, int v) { return u*n+v; };
    for (int u = 0; u < n; ++u) {
        weights[at(u,u)] = 0;
        paths[at(u,u)] = delay[u];
    }
    for (int e = 0; e < m; ++e) {
        int u = edges[3*e], v = edges[3*e+1], w = edges[3*e+2];
        if (u < 0 || u >= n || v < 0 || v >= n || w < 0 || w >= inf) return 1;
        int i = at(u,v);
        if (w < weights[i]) {
            weights[i] = w;
            paths[i] = delay[u]+delay[v];
        }
    }
    for (int k = 0; k < n; ++k) for (int u = 0; u < n; ++u) {
        if (weights[at(u,k)] == inf) continue;
        for (int v = 0; v < n; ++v) {
            if (weights[at(k,v)] == inf) continue;
            const int i = at(u,v), w = weights[at(u,k)]+weights[at(k,v)];
            const double d = paths[at(u,k)] + paths[at(k,v)] - delay[k];
            if (w < weights[i] || (w == weights[i] && d > paths[i])) {
                weights[i] = w;
                paths[i] = d;
            }
        }
    }
    std::vector<double> targets;
    for (int i = 0; i < n*n; ++i) if (weights[i] != inf) targets.push_back(paths[i]);
    std::sort(targets.begin(), targets.end());
    targets.erase(std::unique(targets.begin(), targets.end()), targets.end());
    std::vector<int> d(n+1, 0);
    auto feasible = [&](double target) {
        std::fill(d.begin(), d.end(), 0);
        for (int round = 0; round <= n; ++round) {
            bool changed = false;
            auto constrain = [&](int u, int v, int w) {
                if (d[u] > d[v]+w) { d[u] = d[v]+w; changed = true; }
            };
            for (int e = 0; e < m; ++e) constrain(edges[3*e], edges[3*e+1], edges[3*e+2]);
            for (int u = 0; u < n; ++u) {
                if (fixed[u]) { constrain(u,n,0); constrain(n,u,0); }
                for (int v = 0; v < n; ++v) {
                    const int i = at(u,v);
                    if (weights[i] != inf && paths[i] > target) constrain(u,v,weights[i]-1);
                }
            }
            if (!changed) return true;
        }
        return false;
    };
    size_t lo = 0, hi = targets.size();
    while (lo < hi) {
        const size_t mid = lo+(hi-lo)/2;
        if (feasible(targets[mid])) hi = mid; else lo = mid+1;
    }
    if (lo == targets.size() || !feasible(targets[lo])) return 2;
    for (int u = 0; u < n; ++u) labels[u] = d[u]-d[n];
    *period = targets[lo];
    weights.clear(); weights.shrink_to_fit();
    paths.clear(); paths.shrink_to_fit();
    targets.clear(); targets.shrink_to_fit();
    return 0;
}
