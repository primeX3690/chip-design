// macro.hpp -- hierarchical Macro-Tiles (v14).
//
// A Macro-Tile is a chain of small module instances (members, <= ~40k ANDs each so a worker never holds more than one member) that is treated as ONE module by the
// master: its ILM shell is the series composition of the member shells, its certificate = member certificates + an intra-tile boundary miter, and its id is
// a canonical hash of (library, member ids in order, wiring rule).  Identical macro-tiles therefore exist once in the store however often they are placed.
//
// Wiring rule used everywhere (inside a macro-tile and between placements at the top level):  input port p of instance j  <-  output port (p mod no_{j-1}) of instance j-1;
// instance 0 reads the primary inputs.
//
// Top-level nets are named by GlobalNetId (global_id.hpp): (placement index << 32) | output port.  Dense net numbers for the TopDesign are computed arithmetically
// from the GlobalNetId (no per-net hash map): variant 0 = primary inputs first, then outputs in placement order; variant 1 = the reversed numbering (equivalent netlist, different ids).
#pragma once
#include <chrono>
#include <string>
#include <unordered_map>
#include <vector>
#include "global_id.hpp"
#include "hlec.hpp"
#include "ilm.hpp"

namespace evo {

// ---------------------------------------------------------------------------------------------------------------- ILM composition
inline bool compose_shells(const std::vector<IlmShell>& M, IlmShell& out, std::string* err,
                           std::vector<int32_t>* input_sources = nullptr) {
    out = IlmShell(); const int K = (int)M.size();
    auto fail = [&](const std::string& s) { if (err) *err = s; return false; };
    if (K == 0) return fail("empty macro-tile");
    TNl& R = out.nl; R.nnets = 2; R.alpha.assign(2, 0.f); out.pseudo_in_net.assign(2, 0);
    const bool has_protection = std::any_of(M.begin(), M.end(), [](const IlmShell& s) { return !s.nl.protected_cells.empty(); });
    std::vector<std::vector<int>> mp(K); int cellbase = 0;
    for (int j = 0; j < K; j++) {
        const IlmShell& S = M[j]; const TNl& N = S.nl; mp[j].assign(N.nnets, -1); mp[j][0] = 0; mp[j][1] = 1;
        if (j > 0) {                                                   // member input ports are driven by the previous member's output ports
            const IlmShell& P = M[j - 1]; int no = P.n_out_ports; if (no <= 0) return fail("member without output ports");
            for (int p = 0; p < S.n_in_ports; p++) {
                const int source = p % no;
                mp[j][N.in_ids[p]] = mp[j - 1][P.nl.out_ids[source]];
                if (input_sources) input_sources->push_back(source);
            }
        }
        for (int n = 2; n < N.nnets; n++) if (mp[j][n] < 0) {
            int s = R.nnets++; mp[j][n] = s; R.alpha.push_back(n < (int)N.alpha.size() ? N.alpha[n] : 0.f); out.pseudo_in_net.push_back(n < (int)S.pseudo_in_net.size() ? S.pseudo_in_net[n] : 0);
        }
        for (int c = 0; c < N.nc; c++) {
            int base = (int)R.in.size(); R.in.resize(base + 6, 0); for (int p = 0; p < 6; p++) R.in[base + p] = mp[j][N.in[c * 6 + p]];
            R.out.push_back(mp[j][N.out[c]]); R.type.push_back(N.type.empty() ? S.type[c] : N.type[c]); out.cell_orig.push_back(S.cell_orig[c] + cellbase);
            if (has_protection) R.protected_cells.push_back(N.protected_cells.empty() ? 0 : N.protected_cells[c]);
        }
        for (int f = 0; f < N.nff; f++) { R.ffq.push_back(mp[j][N.ffq[f]]); R.ffd.push_back(mp[j][N.ffd[f]]); R.fftype.push_back(N.fftype[f]); }
        cellbase += S.cells_full;
        out.lump_leak_uw += S.lump_leak_uw; out.lump_dyn_uw += S.lump_dyn_uw; out.lump_area += S.lump_area;
        out.cells_full += S.cells_full; out.ffs_full += S.ffs_full;
    }
    R.net_extra.assign(R.nnets, 0.0);
    for (int j = 0; j < K; j++) { const TNl& N = M[j].nl; if (N.net_extra.empty()) continue; for (int n = 2; n < N.nnets; n++) if (N.net_extra[n] != 0.0) R.net_extra[mp[j][n]] += N.net_extra[n]; }
    // ports of the macro-tile: member 0's input ports, the last member's output ports; pseudo ports of every member stay
    const IlmShell& F = M[0]; const IlmShell& L = M[K - 1];
    out.n_in_ports = F.n_in_ports; out.n_out_ports = L.n_out_ports; out.in_port_cap = F.in_port_cap;
    for (int p = 0; p < F.n_in_ports; p++) { R.in_ids.push_back(mp[0][F.nl.in_ids[p]]); R.in_delay.push_back(F.nl.in_delay[p]); R.in_slew.push_back(F.nl.in_slew[p]); }
    for (int j = 0; j < K; j++) { const TNl& N = M[j].nl; for (size_t i = M[j].n_in_ports; i < N.in_ids.size(); i++) { R.in_ids.push_back(mp[j][N.in_ids[i]]); R.in_delay.push_back(N.in_delay[i]); R.in_slew.push_back(N.in_slew[i]); } }
    for (int o = 0; o < L.n_out_ports; o++) { R.out_ids.push_back(mp[K - 1][L.nl.out_ids[o]]); R.out_delay.push_back(L.nl.out_delay[o]); R.out_load.push_back(L.nl.out_load[o]); }
    for (int j = 0; j < K; j++) { const TNl& N = M[j].nl; for (size_t i = M[j].n_out_ports; i < N.out_ids.size(); i++) { R.out_ids.push_back(mp[j][N.out_ids[i]]); R.out_delay.push_back(N.out_delay[i]); R.out_load.push_back(N.out_load[i]); } }
    R.nc = (int)R.type.size(); R.nff = (int)R.fftype.size(); out.type = R.type; out.cells_kept = R.nc; out.ffs_kept = R.nff;
    out.period = F.period; out.unc = F.unc; out.in_slew = F.in_slew; out.wire_cap = F.wire_cap;
    return true;
}

// ---------------------------------------------------------------------------------------------------------------- top-level chain built from GlobalNetIds
// ids/ni/no are per placement.  Returns false when the design needs more than 2^31 dense nets / 2^32 pin slots (the GlobalNetId itself has no such limit).
inline bool mk_seq_top(const std::vector<uint64_t>& ids, const std::vector<int>& ni, const std::vector<int>& no, int variant, TopDesign& T, std::string* err) {
    const size_t K = ids.size(); T = TopDesign();
    auto fail = [&](const std::string& s) { if (err) *err = s; return false; };
    if (K == 0 || K != ni.size() || K != no.size()) return fail("missing placement descriptors");
    if (K >= (size_t)GID_PI_TILE) return fail("more placements than tile ids");
    std::vector<uint64_t> out_base(K + 1, 0); uint64_t npi = (uint64_t)ni[0], pins = 0;
    for (size_t i = 0; i < K; i++) {
        if (ni[i] < 0 || no[i] < 0 || (!no[i] && i + 1 < K)) return fail("invalid placement port signature");
        out_base[i + 1] = out_base[i] + (uint64_t)no[i]; pins += (uint64_t)ni[i] + (uint64_t)no[i];
    }
    const uint64_t total = npi + out_base[K];
    if (total > 0x7FFFFFFFull) return fail("more than 2^31 dense nets: use a deeper hierarchy level");
    if (pins > 0xFFFFFFFFull) return fail("more than 2^32 pin slots");
    auto dense = [&](GlobalNetId g) -> int32_t { uint32_t t = gid_tile(g), l = gid_local(g); uint64_t d = t == GID_PI_TILE ? l : npi + out_base[t] + l; return (int32_t)(variant == 0 ? d : total - 1 - d); };
    T.n_nets = (int)total; T.inst_module = ids; T.inst_off.resize(K); T.pnets.reserve((size_t)pins);
    for (size_t i = 0; i < K; i++) {
        T.inst_off[i] = (uint32_t)T.pnets.size();
        for (int p = 0; p < ni[i]; p++) T.pnets.push_back(dense(i == 0 ? make_global_net_id(GID_PI_TILE, (uint32_t)p) : make_global_net_id((uint32_t)(i - 1), (uint32_t)(p % no[i - 1]))));
        for (int o = 0; o < no[i]; o++) T.pnets.push_back(dense(make_global_net_id((uint32_t)i, (uint32_t)o)));
        T.ports[ids[i]] = {ni[i], no[i]};
    }
    for (int p = 0; p < ni[0]; p++) T.pi_nets.push_back(dense(make_global_net_id(GID_PI_TILE, (uint32_t)p)));
    for (int o = 0; o < no[K - 1]; o++) T.po_nets.push_back(dense(make_global_net_id((uint32_t)(K - 1), (uint32_t)o)));
    T.pi_arr.assign(T.pi_nets.size(), 0.0); T.po_out_delay.assign(T.po_nets.size(), 0.0); T.po_load.assign(T.po_nets.size(), 0.01);
    return true;
}

struct SeqPart { std::vector<uint64_t> ids; std::vector<int> ni, no; };

}  // namespace evo
