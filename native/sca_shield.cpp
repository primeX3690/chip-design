#include <cstdint>

// Positive and negative rail truth tables for AIG AND. A complemented
// literal is implemented by swapping the rail references at its consumer.
extern "C" std::uint16_t evo_wddl_and_pair() {
    return 0x0e08;
}
