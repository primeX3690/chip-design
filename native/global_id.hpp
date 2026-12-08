// global_id.hpp -- 64-bit GlobalNetId for top-level boundary stitching (v14).
//
//   GlobalNetId = (uint64_t(tile_id) << 32) | local_id
//
// Inside a tile every literal / net index stays a fast uint32_t (AIG literals, mapped-netlist nets, ILM shell nets): nothing in the per-tile flow
// pays for 64-bit ids.  The 64-bit id exists ONLY where tiles are stitched together: tile_id = placement (instance) index at the top level,
// local_id = port index inside that tile.  4 G tiles x 4 G local ids are addressable without overflow, i.e. well beyond 4 G boundary nets.
// The reserved tile id GID_PI_TILE names the primary inputs of the stitched design.
#pragma once
#include <cstdint>

namespace evo {

using GlobalNetId = uint64_t;
constexpr uint32_t GID_PI_TILE = 0xFFFFFFFFu;

constexpr GlobalNetId make_global_net_id(uint32_t tile_id, uint32_t local_id) { return (GlobalNetId(tile_id) << 32) | GlobalNetId(local_id); }
constexpr uint32_t gid_tile(GlobalNetId g) { return (uint32_t)(g >> 32); }
constexpr uint32_t gid_local(GlobalNetId g) { return (uint32_t)(g & 0xFFFFFFFFull); }

static_assert(sizeof(GlobalNetId) == 8, "GlobalNetId must be 64 bit");
static_assert(gid_tile(make_global_net_id(0xFFFFFFFEu, 0xFFFFFFFFu)) == 0xFFFFFFFEu && gid_local(make_global_net_id(0xFFFFFFFEu, 0xFFFFFFFFu)) == 0xFFFFFFFFu, "round trip at the 32-bit limits");
static_assert(make_global_net_id(1, 0) == 4294967296ull, "tile 1 starts at 2^32: ids above 4 G are not truncated");

}  // namespace evo
