// tile_flow.hpp -- per-tile pipeline and the out-of-core hierarchical drivers (Mode A / Mode B) of the 100M-gate flow (v12).
//
//   run_tile  : spec AIG -> optimise -> activity -> power-aware Pareto mapping -> cover -> power-aware LR sizing -> STA/power report
//               -> tile LEC (certificate cache) -> ILM extraction -> serialise {mapped netlist, ILM shell, certificate} into the TileStore
//               -> release everything (arena reset, malloc_trim, page eviction).
//   run_hier  : Mode A (hierarchical SoC: one pipelined MAC tile instantiated K times, deduplicated) or Mode B (T distinct irregular tiles,
//               dedup bypassed), tiles streamed through `jobs` workers under a resident-memory budget, then ILM global STA + boundary sizing and
//               the hierarchical cut-point LEC (tile certificates + boundary miter).
// Parameters travel as a flat double array (enum P_* below) so the C ABI stays stable.
#pragma once
#include <cstdint>
#include <string>
#include <vector>
#include "aig.hpp"
#include "hlec.hpp"
#include "ilm.hpp"
#include "map.hpp"
#include "sta.hpp"
#include "tile_store.hpp"

namespace evo {

enum HierParam {
    P_EFFORT, P_ROUNDS, P_MIN_GAIN, P_MAX_CUTS, P_RECOVERY, P_PARETO_K, P_DELAY_SLACK, P_MAP_TARGET, P_PERIOD, P_UNC, P_IN_SLEW, P_WIRE_CAP,
    P_SIZE_TARGET, P_SIZE_ITERS, P_AREA_PER_DELAY, P_LR_W, P_LR_ETA, P_VDD, P_FREQ_MHZ, P_LEAK_SCALE, P_W_POWER, P_SZ_W_POWER, P_CUT_W_DELAY,
    P_ACT_WORDS, P_ACT_BETA, P_ACT_SETTLE, P_CONFLICT, P_LEC, P_JOBS, P_MODE, P_TOTAL_ANDS, P_TILE_ANDS, P_SEED, P_MAC_W, P_ROWS_PER_STAGE,
    P_NI, P_NOUT, P_REG_EVERY, P_REGS_RANK, P_FAULT, P_RSS_LIMIT_MB, P_EST_BYTES_PER_AND, P_GLOBAL_SIZE, P_GLOBAL_CACHE_MB, P_EVICT, P_MAX_TILES, P_MISWIRE, P_TRIPLE_WIN, P_COUNT
};

struct HierLib {
    const MapLib* ML = nullptr; const TLib* TL = nullptr; std::vector<int> ml2tl; int ff_tl = -1; std::vector<uint64_t> tt; uint8_t lib_hash[32];
};

struct TileRes {
    uint64_t id = 0; int status = 0;                     // 0 ok, 1 mapping failed, 2 other
    long ands_spec = 0, ands_opt = 0, cells = 0, ffs = 0; double area = 0, depth = 0;
    double wns = 0, min_period = 0, dyn_uw = 0, leak_uw = 0; int sizing_swaps = 0;
    int area_recovery_swaps = 0;
    int lec = 2; bool lec_hit = false; double lec_seconds = 0;
    int ilm_cells = 0, ilm_ffs = 0; double ilm_reduction = 0; size_t mapped_bytes = 0, shell_bytes = 0;
    double t_opt = 0, t_act = 0, t_map = 0, t_cover = 0, t_size = 0, t_lec = 0, t_ilm = 0, t_store = 0, t_total = 0;
    size_t rss_peak_bytes = 0;
    double pk_opt = 0, pk_map = 0, pk_size = 0, pk_lec = 0, rss_pre_map = 0, ilm_power_err = 0;      // per-stage resident-set peaks (MB; meaningful when one tile runs at a time)
};

struct HierResult {
    int mode = 0; long instances = 0, unique_modules = 0, tiles_run = 0;
    double and_nodes = 0, mapped_cells = 0, ffs = 0, area = 0, dyn_uw = 0, leak_uw = 0;
    GlobalResult glob; double tile_wns_min = 0;
    int tile_lec_all = 1; long cert_hits = 0, cert_misses = 0; MiterResult miter;
    double ilm_reduction = 0; double ilm_cells = 0, full_cells = 0;
    double peak_rss_mb = 0, seconds = 0, seconds_tiles = 0, seconds_global = 0, seconds_lec_top = 0;
    int jobs_used = 0; double store_mb = 0; long evictions = 0; std::string store_path, note;
    double t_opt = 0, t_map = 0, t_size = 0, t_lec = 0, t_ilm = 0, t_cover = 0, t_act = 0, t_store = 0;
    double tile_peak_rss_mb = 0; long arena_grows = 0;
};

bool run_tile(const HierLib& HL, const Aig& spec, const double* P, TileStore& store, CertCache& certs, TileRes& R, uint64_t* id_out,
              bool greedy_polish = true);
bool run_hier(const HierLib& HL, const double* P, const std::string& store_path, HierResult& R, std::string* err);
struct PartSpec;

std::string hier_json(const HierResult& R);
void default_params(double* P);

}  // namespace evo
