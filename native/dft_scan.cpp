#include <algorithm>

extern "C" int evo_scan_ranges(int bits, int chains, int* offsets) {
    if (bits < 1 || chains < 1 || chains > bits) return 1;
    const int base = bits/chains, extra = bits%chains;
    offsets[0] = 0;
    for (int c = 0; c < chains; ++c) offsets[c+1] = offsets[c]+base+(c<extra);
    return 0;
}
