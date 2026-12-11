// ilm.hpp -- Interface Logic Models and hierarchical (ILM-based) global timing / boundary sizing (v12).
//
// ILM of a tile (Synopsys/Cadence style "interface logic model"): keep only
//     * the input-to-first-FF cones      (combinational cells forward-reachable from a primary input, stopping at flops),
//     * the last-FF-to-output cones      (cells backward-reachable from a primary output, stopping at flops),
//     * combinational feed-through paths (both of the above at once),
//   and the boundary flops; everything else (register-to-register logic) is dropped.  What the dropped logic did to the kept logic is carried by
//     * net_extra   : pin capacitance of the dropped sinks, lumped on the kept driver's net (so kept delays stay exact),
//     * pseudo-inputs: kept cells fed by dropped logic get a primary input with the arrival time / slew of the full-tile STA,
//     * pseudo-outputs: kept nets read by dropped logic get an endpoint whose required time is the full-tile RAT,
//     * lumped leakage / dynamic power / area of the dropped cells.
//   Rise/fall arrivals and RATs of a pseudo port are folded to the pessimistic edge (arrival max, required min); that is the only approximation
//   (the ILM numbers are therefore <= the flat numbers in optimism, never more optimistic: tested against the flat STA).
//   The reduction depends on the design: a pipelined tile whose logic is mostly reg-to-reg shrinks by 90 %+, a purely combinational tile
//   (no flops) is ONE feed-through cone and keeps everything -- the harness reports the measured reduction per design.
//
// Global flow (GlobalSta): instances are processed in topological order; each instance runs the STA of ITS shell with the arrival time / slew
// of the nets driving it and the pin load of the nets it drives (forward), then in reverse order with the required times of its fanout
// (backward).  Only one shell is live per unique module (LRU cache), so the memory of the global analysis is the boundary tables
// (16 B per top-level net), not the gate count.  global_size() re-sizes the boundary cells of every unique module against the worst budget of
// all of its instances (Lagrangian-relaxation sizer on the shell) and records the dirty cells as a patch.
#pragma once
#include <cstdint>
#include <list>
#include <map>
#include <memory>
#include <unordered_map>
#include <vector>
#include "sta.hpp"
#include "tile_store.hpp"

namespace evo {

struct IlmShell {
    TNl nl;                                   // kept cells; in_ids = [module input ports..., pseudo inputs...], out_ids = [module output ports..., pseudo outputs...]
    std::vector<int> type;                    // TLib type of every kept comb cell
    std::vector<int> cell_orig;               // kept comb cell -> index in the full tile netlist
    std::vector<uint8_t> pseudo_in_net;       // per shell net: driven by dropped logic (its switching is charged to the lump)
    std::vector<double> in_port_cap;          // pF: full-tile load (sink pins + wire) of each module input port net
    int n_in_ports = 0, n_out_ports = 0;
    double period = 0, unc = 0, in_slew = 0.05, wire_cap = 0.0015;
    double lump_leak_uw = 0, lump_dyn_uw = 0, lump_area = 0;
    int cells_full = 0, cells_kept = 0, ffs_full = 0, ffs_kept = 0;
    double reduction() const { double f = cells_full + ffs_full; return f > 0 ? 100.0 * (1.0 - (cells_kept + ffs_kept) / f) : 0.0; }
};

// ---- flat binary serialisation (8-byte aligned sections; size pass with p == nullptr)
struct Ser {
    uint8_t* p = nullptr; size_t n = 0;
    template <class T> void pod(const T& v) { raw(&v, sizeof(T)); }
    template <class T> void vec(const std::vector<T>& v) { uint64_t c = v.size(); pod(c); raw(v.data(), c * sizeof(T)); }
    void raw(const void* d, size_t len) {
        size_t aligned = (len + 7) & ~(size_t)7;
        if (p && len) {
            std::memcpy(p + n, d, len);
            if (aligned != len) std::memset(p + n + len, 0, aligned - len);
        }
        n += aligned;
    }
};
struct Des {
    const uint8_t* p; size_t n = 0, cap; bool ok = true;
    Des(const uint8_t* q, size_t c) : p(q), cap(c) {}
    template <class T> void pod(T& v) { raw(&v, sizeof(T)); }
    template <class T> void vec(std::vector<T>& v) { uint64_t c = 0; pod(c); if (!ok || c > (cap - n) / sizeof(T)) { ok = false; return; } v.resize(c); raw(v.data(), c * sizeof(T)); }
    void raw(void* d, size_t len) {
        size_t pad = (8 - len % 8) % 8;
        if (!ok || len > cap - n || pad > cap - n - len) { ok = false; return; }
        if (len) std::memcpy(d, p + n, len);
        n += len + pad;
    }
};
void ser_tnl(Ser& s, const TNl& N);
void des_tnl(Des& d, TNl& N);
void ser_shell(Ser& s, const IlmShell& S);
bool des_shell(const uint8_t* p, size_t n, IlmShell& S);
size_t shell_bytes(const IlmShell& S);

// full-tile STA (run + backward already executed on `type`) -> shell
void extract_ilm(const TLib& L, const TNl& N, const std::vector<int>& type, const Sta& S, const std::vector<float>& alpha, double k_dyn, double leak_scale,
                 IlmShell& out, int boundary_inputs = -1, int boundary_outputs = -1);
// power of the shell's own nets (pseudo-input nets excluded) + lump = power of the full tile
PowerRep shell_power(const TLib& L, const IlmShell& S, double k_dyn, double leak_scale);

// ---------------------------------------------------------------------------------------------------- top level
struct TopDesign {
    int n_nets = 0;
    std::vector<uint64_t> inst_module;                // per instance: module id
    std::vector<uint32_t> inst_off;                   // per instance: offset into pnets; layout [in nets..., out nets...]
    std::vector<int32_t> pnets;
    std::vector<int32_t> pi_nets; std::vector<double> pi_arr;
    std::vector<double> pi_slew;
    std::vector<int32_t> po_nets; std::vector<double> po_out_delay, po_load;
    std::unordered_map<uint64_t, std::pair<int, int>> ports;     // module id -> (n_in, n_out), filled by the caller
};
void ser_top(Ser& s, const TopDesign& T);
bool des_top(const uint8_t* p, size_t n, TopDesign& T);

struct GlobalResult {
    double wns = 0, tns = 0, min_period = 0; int worst_inst = -1; long instances = 0, sta_runs = 0;
    long dirty_cells = 0, dirty_modules = 0; int size_rounds = 0; double wns_before_size = 0;
    long boundary_cells = 0;                           // sum over instances of shell cells (what the global STA actually walked)
    size_t table_bytes = 0;
};
struct GlobalCfg { double period = 10, unc = 0, in_slew = 0.05, wire_cap = 0.0015; int size_iters = 12; bool do_size = true, greedy_polish = true; double w_power = 0, k_dyn = 0, leak_scale = 1e-3; size_t cache_bytes = (size_t)96 << 20; double lr_W = 100, lr_eta = 6; };
bool global_sta(const TLib& L, TileStore& store, const TopDesign& T, const GlobalCfg& cfg, GlobalResult& R, std::string* err);

}  // namespace evo
