#include <cstdint>

// Gate rows in dependency order. State inputs are numbered 0 through 2.
// The two terminal rows implement the vote and the disagreement indicator.
extern "C" void evo_tmr_gates(std::uint8_t* rows) {
    constexpr std::uint8_t network[][3] = {
        {0x8, 0, 1}, {0x8, 1, 2}, {0x8, 0, 2},
        {0xe, 3, 4}, {0xe, 6, 5},
        {0x6, 0, 1}, {0x6, 1, 2}, {0xe, 8, 9},
    };
    for (int i = 0; i < 8; ++i)
        for (int j = 0; j < 3; ++j) rows[3 * i + j] = network[i][j];
}
