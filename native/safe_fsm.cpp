#include <cstdint>

// Systematic shortened Hamming code. Each data bit gets a distinct nonzero
// syndrome column other than the unit columns reserved for parity bits.
extern "C" int evo_fsm_parity(int data_bits, std::uint64_t* masks) {
    if (data_bits < 1 || data_bits > 64) return 0;
    int check_bits = 2;
    while ((1 << check_bits) < data_bits + check_bits + 1) ++check_bits;
    for (int p = 0; p < check_bits; ++p) masks[p] = 0;
    int bit = 0;
    for (int column = 3; bit < data_bits; ++column) {
        if ((column & (column - 1)) == 0) continue;
        for (int p = 0; p < check_bits; ++p)
            if ((column >> p) & 1) masks[p] |= std::uint64_t{1} << bit;
        ++bit;
    }
    return check_bits;
}
