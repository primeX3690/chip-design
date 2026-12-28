// Post-sizing leakage recovery. Trial types have identical pin roles and Boolean functions.
#include "sta.hpp"

extern "C" void evo_batch_wire_cap(void* nl, const double* cap) {
    auto& netlist = *static_cast<evo::TNl*>(nl);
    netlist.net_extra.assign(cap, cap + netlist.nnets);
}

extern "C" int evo_batch_hold(void* lib, void* nl, const int* types, const double* holds,
                              double period, double unc, double slew, double wire_cap, double* slack) {
    const auto& library = *static_cast<evo::TLib*>(lib);
    const auto& netlist = *static_cast<evo::TNl*>(nl);
    evo::Sta sta;
    sta.prepare(library, netlist, {period, unc, slew, wire_cap});
    if (!sta.loop_free) return 1;
    std::vector<double> earliest(netlist.nnets, evo::TINF);
    auto min_delay = [&](const evo::TArc& arc) {
        if (!arc.ok || arc.tab[0] < 0 || arc.tab[1] < 0) return 0.0;
        double lower = evo::TINF;
        for (int e = 0; e < 2; ++e) {
            const auto& values = library.tabs[arc.tab[e]].v;
            lower = std::min(lower, *std::min_element(values.begin(), values.end()));
        }
        // STA can extrapolate outside characterization; use zero for positive cell delays.
        return std::min(0.0, lower);
    };
    for (size_t i = 0; i < netlist.in_ids.size(); ++i) earliest[netlist.in_ids[i]] = netlist.in_delay[i];
    for (int i = 0; i < netlist.nff; ++i) earliest[netlist.ffq[i]] = min_delay(library.cells[netlist.fftype[i]].clkq);
    for (int i : sta.topo) {
        const auto& cell = library.cells[types[i]];
        for (int p = 0; p < cell.nin; ++p) {
            earliest[netlist.out[i]] = std::min(earliest[netlist.out[i]], earliest[netlist.in[6*i+p]] + min_delay(cell.arc[p]));
        }
    }
    for (int i = 0; i < netlist.nff; ++i) slack[i] = earliest[netlist.ffd[i]] - holds[i] - unc;
    earliest.clear(); earliest.shrink_to_fit();
    return 0;
}

extern "C" int evo_leakage_recover(void* lib, void* nl, int* types, const int* replacements,
                                   double period, double unc, double slew, double wire_cap, double margin) {
    const auto& library = *static_cast<evo::TLib*>(lib);
    const auto& netlist = *static_cast<evo::TNl*>(nl);
    if (!netlist.nc) return 0;
    evo::Sta sta;
    sta.prepare(library, netlist, {period, unc, slew, wire_cap});
    if (!sta.loop_free) return -1;
    std::vector<int> current(types, types + netlist.nc);
    sta.run(current);
    if (sta.wns < 0) return 0;
    sta.backward(current);
    int swaps = 0;
    // Try disjoint ranges first. A failed range is split only when its changes violate setup.
    std::vector<int> candidates;
    for (int i = 0; i < netlist.nc; ++i) {
        if (replacements[i] >= 0 && std::isfinite(sta.cell_slack(i)) && sta.cell_slack(i) > margin) candidates.push_back(i);
    }
    std::vector<std::pair<size_t, size_t>> pending;
    if (!candidates.empty()) pending.emplace_back(0, candidates.size());
    while (!pending.empty()) {
        auto [first, last] = pending.back();
        pending.pop_back();
        for (size_t j = first; j < last; ++j) current[candidates[j]] = replacements[candidates[j]];
        sta.run(current);
        if (sta.wns >= 0) {
            for (size_t j = first; j < last; ++j) types[candidates[j]] = current[candidates[j]];
            swaps += static_cast<int>(last-first);
        } else {
            for (size_t j = first; j < last; ++j) current[candidates[j]] = types[candidates[j]];
            if (last-first > 1) {
                const auto mid = first + (last-first)/2;
                pending.emplace_back(mid, last);
                pending.emplace_back(first, mid);
            }
        }
    }
    pending.clear(); pending.shrink_to_fit();
    candidates.clear(); candidates.shrink_to_fit();
    current.clear(); current.shrink_to_fit();
    return swaps;
}
