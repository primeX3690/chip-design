#include <algorithm>
#include <cmath>
#include <limits>

// Lower bound on a bilinearly interpolated delay over a characterized grid.
// The caller checks that slew and load stay within the characterized range.
extern "C" double evo_set_min_delay(int size, const double* samples) {
    double bound = std::numeric_limits<double>::infinity();
    for (int i = 0; i < size; ++i) {
        if (!std::isfinite(samples[i]) || samples[i] <= 0.0) return -1.0;
        bound = std::min(bound, samples[i]);
    }
    return size ? bound : -1.0;
}
