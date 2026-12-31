// Compact-model-inspired room-temperature to cryogenic screening factors.
#include <algorithm>
#include <cmath>

namespace {
double cryo_charge(double headroom, double slope) {
    const double x = headroom / slope;
    return slope * (std::max(x, 0.0) + std::log1p(std::exp(-std::abs(x))));
}
}

// out: threshold shift (V), mobility multiplier, delay multiplier, leakage
// multiplier, room-temperature interconnect C and R multipliers.
extern "C" int evo_cryo_model(double kelvin, double source_v, double vdd, double vt,
                               int stack, double* out) {
    if ((kelvin != 4.2 && kelvin != 77.0) || !std::isfinite(source_v) || source_v <= 0 ||
        !std::isfinite(vdd) || vdd < 0.15 || vdd > 0.60 || !std::isfinite(vt) || vt <= 0 || stack < 1)
        return 1;
    const bool deep = kelvin < 5.0;
    const double shift = deep ? 0.080 : 0.055;
    const double mobility = deep ? 2.25 : 1.65;
    const double series_loss = 0.012 * (stack - 1);
    const double source_charge = cryo_charge(source_v - vt - series_loss, 0.041);
    const double cold_charge = cryo_charge(vdd - vt - shift - series_loss, deep ? 0.012 : 0.019);
    const double delay = (vdd / source_v) * std::pow(source_charge / cold_charge, 1.3) / mobility;
    out[0] = shift;
    out[1] = mobility;
    out[2] = std::clamp(delay, 0.10, 1e8);
    // A residual floor represents leakage paths outside the channel model.
    out[3] = std::max(0.01, mobility * std::exp(-(vt + shift) / (deep ? 0.012 : 0.019) + vt / 0.041));
    out[4] = deep ? 0.97 : 0.99;
    out[5] = deep ? 0.45 : 0.65;
    return 0;
}
