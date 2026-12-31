// Sparse electro-thermal tile solver. SI units throughout the linear solves.
#include <algorithm>
#include <cmath>
#include <limits>
#include <numeric>
#include <vector>

namespace {
struct TileMesh {
    std::vector<int> start, node;
    std::vector<double> link, diagonal;

    TileMesh(int nx, int ny, int nz, const double* g, bool thermal) {
        const int plane = nx * ny;
        const int count = plane * nz;
        start.reserve(count + 1);
        node.reserve(6 * count);
        link.reserve(6 * count);
        diagonal.resize(count);
        for (int z = 0; z < nz; ++z)
            for (int y = 0; y < ny; ++y)
                for (int x = 0; x < nx; ++x) {
                    const int i = z * plane + y * nx + x;
                    start.push_back(int(node.size()));
                    const auto edge = [&](int id, double weight) {
                        node.push_back(id); link.push_back(weight); diagonal[i] += weight;
                    };
                    if (x > 0) edge(i - 1, g[0]);
                    if (x + 1 < nx) edge(i + 1, g[0]);
                    if (y > 0) edge(i - nx, g[1]);
                    if (y + 1 < ny) edge(i + nx, g[1]);
                    if (z > 0) edge(i - plane, g[2]);
                    if (z + 1 < nz) edge(i + plane, g[2]);
                    if (z == 0 && (thermal || x == 0 || y == 0 || x + 1 == nx || y + 1 == ny))
                        diagonal[i] += g[3];
                }
        start.push_back(int(node.size()));
    }

    ~TileMesh() {
        start.clear(); start.shrink_to_fit();
        node.clear(); node.shrink_to_fit();
        link.clear(); link.shrink_to_fit();
        diagonal.clear(); diagonal.shrink_to_fit();
    }

    void multiply(const double* x, double storage, double* y) const {
        for (size_t i = 0; i < diagonal.size(); ++i) {
            double value = (diagonal[i] + storage) * x[i];
            for (int j = start[i]; j < start[i + 1]; ++j) value -= link[j] * x[node[j]];
            y[i] = value;
        }
    }

    bool solve(const double* b, double storage, double* x) const {
        const auto n = diagonal.size();
        std::vector<double> r(n), p(n), z(n), ap(n);
        multiply(x, storage, ap.data());
        for (size_t i = 0; i < n; ++i) {
            r[i] = b[i] - ap[i];
            p[i] = z[i] = r[i] / (diagonal[i] + storage);
        }
        double rz = std::inner_product(r.begin(), r.end(), z.begin(), 0.0);
        const double stop = std::max(1e-28, std::inner_product(b, b + n, b, 0.0) * 1e-18);
        for (size_t k = 0; k <= 4 * n; ++k) {
            if (std::inner_product(r.begin(), r.end(), r.begin(), 0.0) <= stop) return true;
            multiply(p.data(), storage, ap.data());
            const double pap = std::inner_product(p.begin(), p.end(), ap.begin(), 0.0);
            if (!(pap > 0.0) || !std::isfinite(pap)) return false;
            const double step = rz / pap;
            for (size_t i = 0; i < n; ++i) {
                x[i] += step * p[i]; r[i] -= step * ap[i];
                z[i] = r[i] / (diagonal[i] + storage);
            }
            const double next = std::inner_product(r.begin(), r.end(), z.begin(), 0.0);
            const double beta = next / rz;
            for (size_t i = 0; i < n; ++i) p[i] = z[i] + beta * p[i];
            rz = next;
        }
        return false;
    }
};
}

// electrical and thermal each specify lateral x, lateral y, inter-tier and
// reference conductance. Each transient RHS represents one cycle of current.
extern "C" int evo_multiphysics(int nx, int ny, int nz, int cycles, const double* electrical,
                                const double* thermal, double cap_over_dt, const double* mean_current,
                                const double* cycle_current, const double* avg_power, double* static_drop,
                                double* peak_drop, double* rise) {
    if (nx < 1 || ny < 1 || nz < 1 || nx > 128 || ny > 128 || nz > 16 || cycles < 1 || cycles > 256 ||
        !std::isfinite(cap_over_dt) || cap_over_dt < 0) return 1;
    const int n = nx * ny * nz;
    if (n > 32768) return 1;
    for (int i = 0; i < 4; ++i)
        if (!std::isfinite(electrical[i]) || electrical[i] <= 0 || !std::isfinite(thermal[i]) || thermal[i] <= 0)
            return 1;
    for (int i = 0; i < n; ++i)
        if (!std::isfinite(mean_current[i]) || mean_current[i] < 0 || !std::isfinite(avg_power[i]) || avg_power[i] < 0)
            return 1;
    {
        const TileMesh grid(nx, ny, nz, electrical, false);
        std::fill_n(static_drop, n, 0.0);
        if (!grid.solve(mean_current, 0.0, static_drop)) return 2;
        std::copy_n(static_drop, n, peak_drop);
        std::vector<double> drop(static_drop, static_drop + n), rhs(n);
        for (int cycle = 0; cycle < cycles; ++cycle) {
            for (int i = 0; i < n; ++i) {
                const double current = cycle_current[size_t(cycle) * n + i];
                if (!std::isfinite(current) || current < 0) return 1;
                rhs[i] = current + cap_over_dt * drop[i];
            }
            if (!grid.solve(rhs.data(), cap_over_dt, drop.data())) return 2;
            for (int i = 0; i < n; ++i) peak_drop[i] = std::max(peak_drop[i], drop[i]);
        }
        drop.clear(); drop.shrink_to_fit();
        rhs.clear(); rhs.shrink_to_fit();
    }
    const TileMesh grid(nx, ny, nz, thermal, true);
    std::fill_n(rise, n, 0.0);
    return grid.solve(avg_power, 0.0, rise) ? 0 : 2;
}
