// Flat synthesis policy. The mapper and sizer consume the same dynamic-power
// coefficient in uW per pF at the requested activity and cycle frequency.
#include <cmath>

extern "C" int evo_cryo_objective(double vdd, double period_ns, double* out) {
    if (!(vdd >= 0.15 && vdd <= 0.60) || !std::isfinite(period_ns) || period_ns <= 0) return 1;
    out[0] = 0.5 * vdd * vdd * 1000.0 / period_ns;
    out[1] = 24.0;  // Area-flow penalty per uW during timing-constrained mapping.
    out[2] = 8.0;   // Normalized power penalty during Lagrangian sizing.
    return 0;
}
