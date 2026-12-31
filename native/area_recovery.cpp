#include "netlist.hpp"
#include "sat.hpp"
#include "sta.hpp"
#include <array>
#include <numeric>
#include <queue>
#include <unordered_map>

namespace evo {
namespace area_recovery {

constexpr int max_cells = 250000;
constexpr int max_window = 24;
constexpr int electrical_fields = 5;

struct Limits {
    const double* hold;
    const double* cap;
    const double* slew;
    const double* sink_slew;
};

// At a fixed second index an extremum lies at a breakpoint or an endpoint.
template<bool maximum>
double table_bound(const TTable& table, double low, double high, double fixed) {
    auto select = [](double a, double b) { return maximum ? std::max(a, b) : std::min(a, b); };
    double result = select(tlookup(table, low, fixed), tlookup(table, high, fixed));
    for (double x : table.x1) {
        if (x >= high) break;
        if (x > low) result = select(result, tlookup(table, x, fixed));
    }
    return result;
}

struct EarlyEdge {
    double arrival = TINF;
    double min_slew = TINF;
    double max_slew = 0;
};

bool check(const Sta& sta, const std::vector<int>& types, Limits limits, double* report,
           double* violations = nullptr, const double* inherited = nullptr, double* endpoint_hold = nullptr) {
    const auto& n = *sta.N;
    const auto& lib = *sta.L;
    report[0] = sta.wns;
    report[1] = sta.min_period;
    report[2] = TINF;
    report[3] = 0;
    bool electrical_ok = true;
    if (violations) std::fill_n(violations, electrical_fields * size_t(n.nnets), 0.0);
    std::vector<EarlyEdge> early(2 * size_t(n.nnets));
    auto seed = [&](int net, int edge, double delay, double slew) { early[2 * net + edge] = {delay, slew, slew}; };
    auto transition = [&](int net) { return std::max(early[2 * net].max_slew, early[2 * net + 1].max_slew); };
    auto record = [&](int type, int net, double load, double slew, double cap_limit, double slew_limit) {
        ++report[3];
        const size_t index = electrical_fields * size_t(net);
        const double driver = type + 2;
        if (violations) {
            violations[index] = driver;
            violations[index + 1] = load;
            violations[index + 2] = slew;
            violations[index + 3] = cap_limit;
            violations[index + 4] = slew_limit;
        }
        if (!inherited || inherited[index] == 0 ||
            load - cap_limit > std::max(0.0, inherited[index + 1] - inherited[index + 3]) + 1e-12 ||
            slew - slew_limit > std::max(0.0, inherited[index + 2] - inherited[index + 4]) + 1e-12)
            electrical_ok = false;
    };
    auto electrical = [&](int type, int net) {
        const double load = sta.Lnet(net);
        const double slew = std::max({transition(net), sta.slew[2 * net], sta.slew[2 * net + 1]});
        const double slew_limit = std::min(limits.slew[type], limits.sink_slew[net]);
        if (load > limits.cap[type] || slew > slew_limit)
            record(type, net, load, slew, limits.cap[type], slew_limit);
    };
    for (size_t i = 0; i < n.in_ids.size(); ++i) {
        const int net = n.in_ids[i];
        const double slew = n.in_slew.empty() ? sta.C.in_slew : n.in_slew[i];
        for (int e = 0; e < 2; ++e) seed(net, e, n.in_delay[i], slew);
        if (slew > limits.sink_slew[net]) record(-1, net, sta.Lnet(net), slew, TINF, limits.sink_slew[net]);
    }
    for (int f = 0; f < n.nff; ++f) {
        const int type = n.fftype[f], net = n.ffq[f];
        for (int e = 0; e < 2; ++e) seed(net, e, sta.arr[2 * net + e], sta.slew[2 * net + e]);
        electrical(type, net);
    }
    for (int c : sta.topo) {
        const int net = n.out[c], type = types[c];
        const auto& cell = lib.cells[type];
        for (int p = 0; p < cell.nin; ++p) {
            const int input = n.in[6 * c + p];
            const auto& arc = cell.arc[p];
            const double load = sta.Lnet(net);
            for (int ie = 0; ie < 2; ++ie) {
                const auto& from = early[2 * input + ie];
                if (from.arrival == TINF) continue;
                for (int oe = 0; oe < 2; ++oe) {
                    if ((arc.sense == 0 && oe != ie) || (arc.sense == 1 && oe == ie)) continue;
                    auto& to = early[2 * net + oe];
                    if (arc.tab[oe] < 0) {
                        to.arrival = -TINF;
                        to.min_slew = 0;
                        continue;
                    }
                    const auto& delay = lib.tabs[arc.tab[oe]];
                    to.arrival = std::min(to.arrival, from.arrival +
                        table_bound<false>(delay, from.min_slew, from.max_slew, load));
                    const int t = arc.tab[2 + oe];
                    to.min_slew = std::min(to.min_slew, t < 0 ? from.min_slew :
                        table_bound<false>(lib.tabs[t], from.min_slew, from.max_slew, load));
                    to.max_slew = std::max(to.max_slew, t < 0 ? from.max_slew :
                        table_bound<true>(lib.tabs[t], from.min_slew, from.max_slew, load));
                }
            }
        }
        electrical(type, net);
    }
    for (int f = 0; f < n.nff; ++f) {
        double slack = TINF;
        if (!std::isfinite(limits.hold[f])) {
            slack = -TINF;
        } else {
            const auto& cell = lib.cells[n.fftype[f]];
            for (int e = 0; e < 2; ++e) {
                const auto& data = early[2 * n.ffd[f] + e];
                if (data.arrival == TINF) continue;
                const double hold = cell.hold[e] < 0 ? limits.hold[f] :
                    table_bound<true>(lib.tabs[cell.hold[e]], data.min_slew, data.max_slew, sta.C.in_slew);
                slack = std::min(slack, data.arrival - hold - sta.C.unc);
            }
        }
        report[2] = std::min(report[2], slack);
        if (endpoint_hold) endpoint_hold[f] = slack;
    }
    return report[0] >= 0 && report[2] >= 0 && electrical_ok;
}

// Measure and rank the real capture endpoints before topology recovery.
void fix_hold_violations_first(const Sta& sta, Limits limits, double* report,
                               double* violations, double* endpoint_hold) {
    check(sta, sta.N->type, limits, report, violations, nullptr, endpoint_hold);
}

void protect_sky130_frequency(Sta& sta, double* slack, uint8_t* critical) {
    sta.backward(sta.N->type);
    std::vector<std::pair<double, int>> ranked;
    for (int cell : sta.topo) {
        const double absolute = sta.cell_slack(cell);
        slack[cell] = absolute - sta.wns;
        if (absolute != TINF) ranked.emplace_back(slack[cell], cell);
    }
    std::sort(ranked.begin(), ranked.end());
    const size_t count = (ranked.size() * 15 + 99) / 100;
    for (size_t i = 0; i < ranked.size(); ++i)
        if (i < count || ranked[i].first < 0.25) critical[ranked[i].second] = 1;
}

class SizingTiming {
public:
    Sta& sta;
    std::vector<int>& types;
    std::vector<int> rank, flop;
    std::vector<uint8_t> queued;

    SizingTiming(Sta& timing, std::vector<int>& cells)
        : sta(timing), types(cells), rank(cells.size()), flop(sta.N->nnets, -1), queued(cells.size()) {
        for (size_t i = 0; i < sta.topo.size(); ++i) rank[sta.topo[i]] = static_cast<int>(i);
        for (int f = 0; f < sta.N->nff; ++f) flop[sta.N->ffq[f]] = f;
    }

    void update(const std::vector<std::pair<int, int>>& changes) {
        const auto& n = *sta.N;
        const auto& lib = *sta.L;
        std::priority_queue<int, std::vector<int>, std::greater<int>> pending;
        auto enqueue = [&](int cell) {
            if (cell >= 0 && !queued[cell]) {
                queued[cell] = 1;
                pending.push(rank[cell]);
            }
        };
        auto propagate = [&](int net) {
            for (int k = sta.sstart[net]; k < sta.sstart[net + 1]; ++k) enqueue(sta.scell[k]);
        };
        for (auto [cell, type] : changes) {
            const auto& old = lib.cells[types[cell]];
            const auto& replacement = lib.cells[type];
            types[cell] = type;
            enqueue(cell);
            for (int p = 0; p < old.nin; ++p) {
                if (old.cap[p] == replacement.cap[p]) continue;
                const int net = n.in[6 * cell + p];
                sta.load[net] += replacement.cap[p] - old.cap[p];
                enqueue(sta.drv[net]);
                if (flop[net] >= 0) {
                    sta.eval_launch(flop[net]);
                    propagate(net);
                }
            }
        }
        while (!pending.empty()) {
            const int cell = sta.topo[pending.top()];
            pending.pop();
            queued[cell] = 0;
            const int i = 2 * n.out[cell];
            const double ar = sta.arr[i], af = sta.arr[i + 1], sr = sta.slew[i], sf = sta.slew[i + 1];
            sta.eval_cell(cell, types[cell]);
            if (ar != sta.arr[i] || af != sta.arr[i + 1] || sr != sta.slew[i] || sf != sta.slew[i + 1])
                propagate(n.out[cell]);
        }
        sta.endpoints();
    }
};

int accelerate_critical_paths(const TLib& lib, const TNl& n, const TCons& cons, Limits limits,
                              const uint8_t* locked, const uint8_t* usable, double target, int* result) {
    Sta sta;
    sta.prepare(lib, n, cons);
    if (!sta.loop_free) return -1;
    auto types = n.type;
    sta.run(types);
    double report[4];
    std::vector<double> inherited(electrical_fields * size_t(n.nnets));
    check(sta, types, limits, report, inherited.data());
    if (!(report[0] >= 0 && report[2] >= 0)) return 0;
    const double baseline = sta.min_period;
    const double area = std::accumulate(types.begin(), types.end(), 0.0,
        [&](double sum, int type) { return sum + lib.cells[type].area; });
    double budget = 0.025 * area;
    SizingTiming timing(sta, types);
    int accepted = 0;
    for (; accepted < 48 && sta.min_period > target; ++accepted) {
        sta.run(types);
        const double period = sta.min_period;
        sta.backward(types);
        std::vector<std::pair<double, int>> on_path;
        for (int c : sta.topo) {
            if (!locked[c] && usable[types[c]] && lib.cells[types[c]].fam >= 0 &&
                sta.cell_slack(c) - sta.wns < 0.25)
                on_path.emplace_back(sta.cell_slack(c), c);
        }
        std::sort(on_path.begin(), on_path.end());
        double score = 0;
        int winner = -1, replacement = -1, tried = 0;
        for (auto [slack, c] : on_path) {
            const int old = types[c];
            int siblings = 0;
            for (int type : lib.fam[lib.cells[old].fam]) {
                const double cost = lib.cells[type].area - lib.cells[old].area;
                if (!usable[type] || cost <= 0 || cost > budget) continue;
                if (++siblings > 3) break;
                ++tried;
                timing.update({{c, type}});
                const double gain = period - sta.min_period;
                if (gain > 1e-5 && gain / cost > score &&
                    check(sta, types, limits, report, nullptr, inherited.data())) {
                    score = gain / cost;
                    winner = c;
                    replacement = type;
                }
                timing.update({{c, old}});
            }
            if (tried >= 72) break;
        }
        if (winner < 0) break;
        budget -= lib.cells[replacement].area - lib.cells[types[winner]].area;
        timing.update({{winner, replacement}});
    }
    sta.run(types);
    if (sta.min_period >= baseline || !check(sta, types, limits, report, nullptr, inherited.data())) return 0;
    std::copy(types.begin(), types.end(), result);
    return accepted;
}

bool true_area_reduction(const TCell& old, const TCell& next) {
    return next.area < old.area && next.leak <= old.leak &&
           std::equal(next.cap, next.cap + next.nin, old.cap, std::less_equal<double>());
}

int downsize_non_critical_cells(const TLib& lib, const TNl& n, const TCons& cons, Limits limits,
                              const uint8_t* locked, const uint8_t* usable, double margin, int* result,
                              bool equal_area_power = false) {
    Sta sta;
    sta.prepare(lib, n, cons);
    if (!sta.loop_free) return -1;
    auto types = n.type;
    sta.run(types);
    double report[4];
    std::vector<double> inherited(electrical_fields * size_t(n.nnets));
    check(sta, types, limits, report, inherited.data());
    if (!(report[0] >= 0 && report[2] >= 0)) return 0;
    const double baseline_period = sta.min_period;
    sta.backward(types);
    auto improves = [&](const TCell& old, int type) {
        if (!usable[type]) return false;
        const auto& next = lib.cells[type];
        if (!equal_area_power) return true_area_reduction(old, next);
        return next.area == old.area && next.leak <= old.leak &&
               std::equal(next.cap, next.cap + next.nin, old.cap, std::less_equal<double>()) &&
               (next.leak < old.leak || !std::equal(next.cap, next.cap + next.nin, old.cap));
    };
    std::vector<std::pair<double, int>> candidates;
    for (int c : sta.topo) {
        const auto& cell = lib.cells[types[c]];
        if (!locked[c] && usable[types[c]] && cell.fam >= 0 && sta.cell_slack(c) > margin &&
            std::any_of(lib.fam[cell.fam].begin(), lib.fam[cell.fam].end(), [&](int type) {
                return improves(cell, type);
            }))
            candidates.emplace_back(-sta.cell_slack(c), c);
    }
    std::sort(candidates.begin(), candidates.end());
    SizingTiming timing(sta, types);
    std::vector<std::pair<int, int>> changes, undo;
    int accepted = 0, trials = 0;
    const int batch = std::max(16, n.nc / 16);
    for (size_t first = 0; first < candidates.size() && trials < 96;) {
        const size_t end = std::min(first + batch, candidates.size());
        for (size_t count = end - first; count && trials < 96; count /= 2) {
            changes.clear();
            undo.clear();
            for (size_t i = first; i < first + count; ++i) {
                const int c = candidates[i].second;
                const auto& old = lib.cells[types[c]];
                for (int type : lib.fam[old.fam]) {
                    const auto& next = lib.cells[type];
                    if (next.area > old.area) break;
                    if (!improves(old, type)) continue;
                    changes.emplace_back(c, type);
                    undo.emplace_back(c, types[c]);
                    break;
                }
            }
            if (changes.empty()) {
                first += count;
                break;
            }
            ++trials;
            timing.update(changes);
            if (sta.min_period <= baseline_period + 1e-12 &&
                check(sta, types, limits, report, nullptr, inherited.data())) {
                accepted += static_cast<int>(changes.size());
                first += count;
                break;
            }
            timing.update(undo);
            if (count == 1) {
                // A larger equivalent can still fit when the smallest one fails.
                const int c = undo.front().first;
                const auto& old = lib.cells[types[c]];
                for (int type : lib.fam[old.fam]) {
                    const auto& next = lib.cells[type];
                    if (next.area > old.area || trials >= 96) break;
                    if (type == changes.front().second || !improves(old, type)) continue;
                    ++trials;
                    timing.update({{c, type}});
                    if (sta.min_period <= baseline_period + 1e-12 &&
                        check(sta, types, limits, report, nullptr, inherited.data())) {
                        ++accepted;
                        break;
                    }
                    timing.update(undo);
                }
                ++first;
            }
        }
    }
    // Validate the committed types from a fresh timing state.
    sta.run(types);
    if (sta.min_period > baseline_period + 1e-12 ||
        !check(sta, types, limits, report, nullptr, inherited.data())) return 0;
    std::copy(types.begin(), types.end(), result);
    return accepted;
}

struct Edit {
    int type = -1;
    std::array<int, 6> inputs{};
};

struct MappedRecovery {
    const TLib& lib;
    const TNl& n;
    const uint64_t* tables;
    const uint8_t* usable;
    const uint8_t* locked;
    const uint8_t* frozen;
    const uint8_t* roots;
    Sta graph;
    std::vector<int> redirect, rank;
    std::vector<uint8_t> boundary, reserved;
    std::vector<Edit> edits;

    MappedRecovery(const TLib& l, const TNl& netlist, const uint64_t* table,
                   const uint8_t* use, const uint8_t* lock, const uint8_t* freeze, const uint8_t* selected)
        : lib(l), n(netlist), tables(table), usable(use), locked(lock), frozen(freeze), roots(selected),
          redirect(n.nnets), rank(n.nc), boundary(n.nnets), reserved(n.nc), edits(n.nc) {
        graph.prepare(lib, n, {});
        std::iota(redirect.begin(), redirect.end(), 0);
        for (size_t i = 0; i < graph.topo.size(); ++i) rank[graph.topo[i]] = static_cast<int>(i);
        for (int net : n.out_ids) boundary[net] = 1;
        for (int net : n.ffd) boundary[net] = 1;
        for (int net = 0; net < n.nnets; ++net) boundary[net] |= frozen[net];
        for (int c = 0; c < n.nc; ++c) {
            edits[c].type = n.type[c];
            std::copy_n(&n.in[c * 6], 6, edits[c].inputs.begin());
        }
    }

    int resolve(int net) const {
        while (redirect[net] != net) net = redirect[net];
        return net;
    }
    bool mutable_cell(int c) const {
        return c >= 0 && !locked[c] && !frozen[n.out[c]] && usable[n.type[c]];
    }
    int arity(int c) const { return lib.cells[n.type[c]].nin; }
    int input(int c, int p) const { return n.in[6 * c + p]; }

    int collapse_buffers_and_inverters() {
        int collapsed = 0;
        for (int c : graph.topo) {
            if (!mutable_cell(c) || (roots && !roots[c]) || arity(c) != 1) continue;
            const int original = input(c, 0), in = resolve(original);
            const uint64_t tt = tables[n.type[c]];
            int replacement = -1;
            if (tt == 2) replacement = in;
            if (tt == 1) {
                const int prev = graph.drv[in];
                if (mutable_cell(prev) && arity(prev) == 1 && tables[n.type[prev]] == 1)
                    replacement = resolve(input(prev, 0));
            }
            if (replacement < 0) continue;
            redirect[n.out[c]] = replacement;
            edits[c].type = -1;
            ++collapsed;
        }
        return collapsed;
    }

    // External leaves are free unless this bounded fanin expansion proves
    // relations between them. A SAT model can therefore only suppress a rewrite.
    bool unreachable(const std::vector<int>& leaves, uint64_t mismatch) const {
        if (!mismatch) return true;
        std::vector<int> nets = leaves;
        std::vector<int> encode;
        for (size_t i = 0; i < nets.size() && encode.size() < 12; ++i) {
            const int c = graph.drv[nets[i]];
            if (c < 0 || reserved[c] || !usable[n.type[c]] || locked[c] || arity(c) > 4) continue;
            encode.push_back(c);
            for (int p = 0; p < arity(c); ++p) {
                const int x = input(c, p);
                if (std::find(nets.begin(), nets.end(), x) == nets.end()) nets.push_back(x);
            }
        }
        if (encode.empty()) return false;
        Sat sat(static_cast<int>(nets.size()));
        auto variable = [&](int net) {
            return 2 * static_cast<int>(std::find(nets.begin(), nets.end(), net) - nets.begin());
        };
        for (int constant : {0, 1}) {
            if (std::find(nets.begin(), nets.end(), constant) != nets.end())
                sat.add_clause({variable(constant) ^ (1 - constant)});
        }
        for (int c : encode) {
            for (int a = 0; a < (1 << arity(c)); ++a) {
                std::vector<int> clause;
                for (int p = 0; p < arity(c); ++p) clause.push_back(variable(input(c, p)) ^ ((a >> p) & 1));
                clause.push_back(variable(n.out[c]) ^ (1 - ((tables[n.type[c]] >> a) & 1)));
                sat.add_clause(std::move(clause));
            }
        }
        for (int a = 0; a < (1 << leaves.size()); ++a) {
            if ((mismatch >> a) & 1) continue;
            std::vector<int> clause;
            for (size_t p = 0; p < leaves.size(); ++p) clause.push_back(2 * static_cast<int>(p) ^ ((a >> p) & 1));
            sat.add_clause(std::move(clause));
        }
        return sat.solve(128) == Sat::UNSAT;
    }

    bool cut(int root, int k, std::vector<int>& cone, std::vector<int>& leaves) const {
        auto collect = [&] {
            leaves.clear();
            for (int c : cone) for (int p = 0; p < arity(c); ++p) {
                const int net = input(c, p);
                if (net < 2 || std::find(cone.begin(), cone.end(), graph.drv[net]) != cone.end()) continue;
                if (std::find(leaves.begin(), leaves.end(), net) == leaves.end()) leaves.push_back(net);
            }
            return leaves.size() <= static_cast<size_t>(k);
        };
        if (!collect()) return false;
        for (int round = 0; round < 5; ++round) {
            bool expanded = false;
            const auto frontier = leaves;
            for (int net : frontier) {
                const int prev = graph.drv[net];
                if (!mutable_cell(prev) || reserved[prev] || cone.size() == max_window) continue;
                cone.push_back(prev);
                if (collect()) { expanded = true; break; }
                cone.pop_back();
                collect();
            }
            if (!expanded) break;
        }
        return std::find(cone.begin(), cone.end(), root) != cone.end();
    }

    Edit factor_cut(int spare, const std::vector<int>& leaves, const std::array<std::vector<int>, 7>& choices,
                    const uint64_t* patterns, uint64_t mask, uint64_t natural, uint64_t care, double budget) {
        Edit result, factor;
        std::array<uint8_t, 16> tried{};
        for (int type : choices[2]) {
            const uint64_t tt = tables[type] & 15;
            if (tried[tt]) continue;
            tried[tt] = 1;
            const double area = lib.cells[type].area;
            for (size_t a = 0; a < leaves.size(); ++a) for (size_t b = 0; b < leaves.size(); ++b) {
                if (a == b) continue;
                const uint64_t arguments[] = {patterns[a] & mask, patterns[b] & mask};
                const auto term = eval_tt_words(tt, 2, arguments, mask);
                for (size_t width = 2; width <= std::min<size_t>(4, leaves.size()); ++width) {
                    for (int root_type : choices[width]) {
                        const double combined = area + lib.cells[root_type].area;
                        if (combined >= budget) break;
                        std::array<int, 6> order{};
                        std::iota(order.begin(), order.begin() + leaves.size(), 0);
                        do {
                            for (size_t slot = 0; slot < width; ++slot) {
                                uint64_t args[6]{};
                                std::array<int, 6> ins{};
                                size_t source = 0;
                                for (size_t p = 0; p < width; ++p) {
                                    if (p == slot) {
                                        args[p] = term;
                                        ins[p] = n.out[spare];
                                    } else {
                                        const int leaf = order[source++];
                                        args[p] = patterns[leaf] & mask;
                                        ins[p] = leaves[leaf];
                                    }
                                }
                                if ((eval_tt_words(tables[root_type], static_cast<int>(width), args, mask) ^ natural) & care)
                                    continue;
                                result = {root_type, ins};
                                factor = {type, {leaves[a], leaves[b]}};
                                budget = combined;
                                break;
                            }
                            if (combined == budget) break;
                            std::reverse(order.begin() + width - 1, order.begin() + leaves.size());
                        } while (std::next_permutation(order.begin(), order.begin() + leaves.size()));
                    }
                }
            }
        }
        if (result.type >= 0) edits[spare] = factor;
        return result;
    }

    int sat_dont_care_opt() {
        static constexpr uint64_t patterns[] = {
            0xAAAAAAAAAAAAAAAAull, 0xCCCCCCCCCCCCCCCCull, 0xF0F0F0F0F0F0F0F0ull,
            0xFF00FF00FF00FF00ull, 0xFFFF0000FFFF0000ull, 0xFFFFFFFF00000000ull
        };
        std::array<std::vector<int>, 7> choices;
        for (size_t t = 0; t < lib.cells.size(); ++t)
            if (usable[t]) choices[lib.cells[t].nin].push_back(static_cast<int>(t));
        for (auto& group : choices) std::sort(group.begin(), group.end(), [&](int a, int b) {
            return std::tie(lib.cells[a].area, a) < std::tie(lib.cells[b].area, b);
        });
        int rewritten = 0;
        for (auto it = graph.topo.rbegin(); it != graph.topo.rend(); ++it) {
            const int root = *it, output = n.out[root];
            if (!mutable_cell(root) || (roots && !roots[root]) || reserved[root] || !arity(root)) continue;
            for (int k = 4; k <= 6; ++k) {
                std::vector<int> cone{root}, leaves;
                if (!cut(root, k, cone, leaves)) continue;
                const auto data_leaves = leaves;
                const auto fanin = cone;
                if (!boundary[output]) {
                    // Include two fanout levels when their side inputs fit the cut.
                    std::vector<int> frontier{root};
                    for (int level = 0; level < 2; ++level) {
                        std::vector<int> next;
                        for (int c : frontier) {
                            const int net = n.out[c];
                            for (int s = graph.sstart[net]; s < graph.sstart[net + 1]; ++s) {
                                const int sink = graph.scell[s];
                                if (!mutable_cell(sink) || reserved[sink] || cone.size() == max_window ||
                                    std::find(cone.begin(), cone.end(), sink) != cone.end()) continue;
                                auto side = leaves;
                                for (int p = 0; p < arity(sink); ++p) {
                                    const int x = input(sink, p);
                                    if (x >= 2 && std::find(cone.begin(), cone.end(), graph.drv[x]) == cone.end() &&
                                        std::find(side.begin(), side.end(), x) == side.end()) side.push_back(x);
                                }
                                if (side.size() > static_cast<size_t>(k)) continue;
                                leaves.swap(side);
                                cone.push_back(sink);
                                next.push_back(sink);
                            }
                        }
                        frontier.swap(next);
                    }
                }
                std::sort(cone.begin(), cone.end(), [&](int a, int b) { return rank[a] < rank[b]; });
                const uint64_t mask = FULLm(static_cast<int>(leaves.size()));
                auto evaluate = [&](int force) {
                    std::vector<uint64_t> values;
                    for (int c : cone) {
                        uint64_t args[6]{};
                        for (int p = 0; p < arity(c); ++p) {
                            const int x = input(c, p);
                            const auto driver = std::find(cone.begin(), cone.end(), graph.drv[x]);
                            if (x == 1) args[p] = mask;
                            else if (x >= 2 && driver != cone.end()) args[p] = values[driver - cone.begin()];
                            else if (x >= 2) args[p] = patterns[std::find(leaves.begin(), leaves.end(), x) - leaves.begin()] & mask;
                        }
                        values.push_back(c == root && force >= 0 ? (force ? mask : 0) :
                                         eval_tt_words(tables[n.type[c]], arity(c), args, mask));
                    }
                    return values;
                };
                const auto root_index = std::find(cone.begin(), cone.end(), root) - cone.begin();
                const uint64_t natural = evaluate(-1)[root_index];
                const auto low = evaluate(0), high = evaluate(1);
                uint64_t care = 0;
                for (size_t i = 0; i < cone.size(); ++i) {
                    const int net = n.out[cone[i]];
                    bool observable = boundary[net];
                    for (int s = graph.sstart[net]; s < graph.sstart[net + 1] && !observable; ++s)
                        observable = std::find(cone.begin(), cone.end(), graph.scell[s]) == cone.end();
                    if (observable) care |= low[i] ^ high[i];
                }
                auto equivalent = [&](uint64_t tt) { return unreachable(leaves, (tt ^ natural) & care); };
                int target = -1;
                if (equivalent(0)) target = 0;
                else if (equivalent(mask)) target = 1;
                for (size_t p = 0; p < data_leaves.size() && target < 0; ++p)
                    if (equivalent(patterns[p] & mask)) target = data_leaves[p];
                if (target >= 0) {
                    redirect[output] = target;
                    edits[root].type = -1;
                } else {
                    // Cover the cut by a single characterized gate. Credit only
                    // fanin cells whose full fanout lies in the removable cone.
                    std::vector<int> removed{root};
                    double budget = lib.cells[n.type[root]].area;
                    for (auto fi = cone.rbegin(); fi != cone.rend(); ++fi) {
                        const int c = *fi, net = n.out[c];
                        if (c == root || boundary[net] ||
                            std::find(fanin.begin(), fanin.end(), c) == fanin.end()) continue;
                        bool exclusive = true;
                        for (int s = graph.sstart[net]; s < graph.sstart[net + 1]; ++s)
                            exclusive &= std::find(removed.begin(), removed.end(), graph.scell[s]) != removed.end();
                        if (exclusive) {
                            removed.push_back(c);
                            budget += lib.cells[n.type[c]].area;
                        }
                    }
                    Edit best;
                    for (size_t width = 1; width <= data_leaves.size(); ++width) {
                        if (removed.size() == 1 && width >= static_cast<size_t>(arity(root))) break;
                        for (int type : choices[width]) {
                            const double area = lib.cells[type].area;
                            if (area >= budget) break;
                            std::array<int, 6> order{};
                            std::iota(order.begin(), order.begin() + data_leaves.size(), 0);
                            do {
                                uint64_t args[6]{};
                                for (size_t p = 0; p < width; ++p) args[p] = patterns[order[p]] & mask;
                                const auto tt = eval_tt_words(tables[type], static_cast<int>(width), args, mask);
                                // Reserve SAT for the constant/literal candidates.
                                if (!((tt ^ natural) & care)) {
                                    best.type = type;
                                    for (size_t p = 0; p < width; ++p) best.inputs[p] = data_leaves[order[p]];
                                    budget = area;
                                    break;
                                }
                                std::reverse(order.begin() + width, order.begin() + data_leaves.size());
                            } while (width <= 3 && std::next_permutation(order.begin(), order.begin() + data_leaves.size()));
                        }
                    }
                    if (best.type < 0 && removed.size() >= 3 && data_leaves.size() >= 3)
                        best = factor_cut(removed.back(), data_leaves, choices, patterns, mask, natural, care, budget);
                    if (best.type < 0) continue;
                    edits[root] = best;
                }
                for (int c : cone) reserved[c] = 1;
                for (int x : leaves) if (graph.drv[x] >= 0) reserved[graph.drv[x]] = 1;
                ++rewritten;
                break;
            }
        }
        return rewritten;
    }

    int sweep() {
        std::vector<uint8_t> live(n.nc);
        std::vector<int> pending;
        auto use = [&](int net) {
            const int c = graph.drv[resolve(net)];
            if (c >= 0 && !live[c]) { live[c] = 1; pending.push_back(c); }
        };
        for (int net = 0; net < n.nnets; ++net) if (boundary[net]) use(net);
        for (int c = 0; c < n.nc; ++c) if (locked[c]) use(n.out[c]);
        for (size_t i = 0; i < pending.size(); ++i) {
            const auto& edit = edits[pending[i]];
            for (int p = 0; p < lib.cells[edit.type].nin; ++p) use(edit.inputs[p]);
        }
        int dead = 0;
        for (int c = 0; c < n.nc; ++c) {
            if (live[c] || edits[c].type < 0) continue;
            edits[c].type = -1;
            ++dead;
        }
        return dead;
    }
};

void pack_multi_bit_ffs(int n, const int* classes, int widths, int* banks) {
    std::vector<int> order(n);
    std::iota(order.begin(), order.end(), 0);
    std::sort(order.begin(), order.end(), [&](int a, int b) {
        return std::tie(classes[a], a) < std::tie(classes[b], b);
    });
    std::fill_n(banks, n, -1);
    for (int i = 0; i < n;) {
        int end = i + 1;
        while (end < n && classes[order[i]] == classes[order[end]]) ++end;
        for (int width : {8, 4, 2}) {
            if (!(widths & width)) continue;
            while (end - i >= width) {
                for (int j = i; j < i + width; ++j) banks[order[j]] = order[i];
                i += width;
            }
        }
        i = end;
    }
}

}  // namespace area_recovery
}  // namespace evo

extern "C" int evo_area_check_detailed(void* lib, void* nl, double period, double unc, double slew, double wire,
                                       const double* hold, const double* cap, const double* transition,
                                       const double* sink_slew, double* report, double* violations) {
    const auto& n = *static_cast<const evo::TNl*>(nl);
    if (n.nc > evo::area_recovery::max_cells) return 2;
    evo::Sta sta;
    sta.prepare(*static_cast<const evo::TLib*>(lib), n, {period, unc, slew, wire});
    if (!sta.loop_free) return 1;
    sta.run(n.type);
    return evo::area_recovery::check(sta, n.type, {hold, cap, transition, sink_slew}, report, violations) ? 0 : 3;
}

extern "C" int evo_area_check(void* lib, void* nl, double period, double unc, double slew, double wire,
                              const double* hold, const double* cap, const double* transition,
                              const double* sink_slew, double* report) {
    return evo_area_check_detailed(lib, nl, period, unc, slew, wire, hold, cap, transition, sink_slew, report, nullptr);
}

extern "C" int evo_area_endpoints(void* lib, void* nl, double period, double unc, double slew, double wire,
                                  const double* hold, const double* cap, const double* transition,
                                  const double* sink_slew, double* report, double* violations,
                                  double* endpoint_hold, double* slack, uint8_t* critical) {
    const auto& n = *static_cast<const evo::TNl*>(nl);
    if (n.nc > evo::area_recovery::max_cells) return 2;
    evo::Sta sta;
    sta.prepare(*static_cast<const evo::TLib*>(lib), n, {period, unc, slew, wire});
    if (!sta.loop_free) return 1;
    sta.run(n.type);
    evo::area_recovery::fix_hold_violations_first(sta, {hold, cap, transition, sink_slew},
                                                  report, violations, endpoint_hold);
    if (critical) evo::area_recovery::protect_sky130_frequency(sta, slack, critical);
    return 0;
}

extern "C" int evo_area_downsize(void* lib, void* nl, double period, double unc, double slew, double wire,
                                 const double* hold, const double* cap, const double* transition,
                                 const double* sink_slew, const uint8_t* locked, const uint8_t* usable,
                                 double margin, int* types) {
    const auto& n = *static_cast<const evo::TNl*>(nl);
    if (n.nc > evo::area_recovery::max_cells) return -2;
    return evo::area_recovery::downsize_non_critical_cells(*static_cast<const evo::TLib*>(lib), n,
        {period, unc, slew, wire}, {hold, cap, transition, sink_slew}, locked, usable, margin, types);
}

extern "C" int evo_area_accelerate(void* lib, void* nl, double period, double unc, double slew, double wire,
                                    const double* hold, const double* cap, const double* transition,
                                    const double* sink_slew, const uint8_t* locked, const uint8_t* usable,
                                    double target, int* types) {
    const auto& n = *static_cast<const evo::TNl*>(nl);
    if (n.nc > evo::area_recovery::max_cells) return -2;
    return evo::area_recovery::accelerate_critical_paths(*static_cast<const evo::TLib*>(lib), n,
        {period, unc, slew, wire}, {hold, cap, transition, sink_slew}, locked, usable, target, types);
}

extern "C" int evo_area_reduce_switching(void* lib, void* nl, double period, double unc, double slew, double wire,
                                         const double* hold, const double* cap, const double* transition,
                                         const double* sink_slew, const uint8_t* locked, const uint8_t* usable,
                                         double margin, int* types) {
    const auto& n = *static_cast<const evo::TNl*>(nl);
    if (n.nc > evo::area_recovery::max_cells) return -2;
    return evo::area_recovery::downsize_non_critical_cells(*static_cast<const evo::TLib*>(lib), n,
        {period, unc, slew, wire}, {hold, cap, transition, sink_slew}, locked, usable, margin, types, true);
}

extern "C" int evo_area_logic_batch(void* lib, void* nl, int mode, const uint64_t* tables, const uint8_t* usable,
                                    const uint8_t* locked, const uint8_t* frozen, int* types, int* pins,
                                    int* aliases, int* counts, const uint8_t* roots) {
    const auto& n = *static_cast<const evo::TNl*>(nl);
    if (n.nc > evo::area_recovery::max_cells) return 2;
    evo::area_recovery::MappedRecovery pass(*static_cast<const evo::TLib*>(lib), n, tables, usable, locked, frozen, roots);
    if (!pass.graph.loop_free) return 1;
    counts[0] = mode == 0 ? pass.collapse_buffers_and_inverters() : pass.sat_dont_care_opt();
    counts[1] = pass.sweep();
    for (int c = 0; c < n.nc; ++c) {
        types[c] = pass.edits[c].type;
        for (int p = 0; p < 6; ++p) pins[6 * c + p] = pass.resolve(pass.edits[c].inputs[p]);
    }
    for (int net = 0; net < n.nnets; ++net) aliases[net] = pass.resolve(net);
    return 0;
}

extern "C" int evo_area_logic(void* lib, void* nl, int mode, const uint64_t* tables, const uint8_t* usable,
                              const uint8_t* locked, const uint8_t* frozen, int* types, int* pins,
                              int* aliases, int* counts) {
    return evo_area_logic_batch(lib, nl, mode, tables, usable, locked, frozen, types, pins, aliases, counts, nullptr);
}

extern "C" void evo_area_mbff_banks(int n, const int* classes, int widths, int* banks) {
    evo::area_recovery::pack_multi_bit_ffs(n, classes, widths, banks);
}

extern "C" void evo_area_library(void* library, const double* hold, const double* cap, const double* slew) {
    auto& lib = *static_cast<evo::TLib*>(library);
    lib.recovery_hold.assign(hold, hold + lib.cells.size());
    lib.recovery_cap.assign(cap, cap + lib.cells.size());
    lib.recovery_slew.assign(slew, slew + lib.cells.size());
}

extern "C" void evo_area_hold_tables(void* library, const int* table) {
    auto& lib = *static_cast<evo::TLib*>(library);
    for (size_t i = 0; i < lib.cells.size(); ++i) {
        lib.cells[i].hold[0] = table[2 * i];
        lib.cells[i].hold[1] = table[2 * i + 1];
    }
}
