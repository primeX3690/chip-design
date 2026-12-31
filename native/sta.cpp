#include "sta.hpp"
#include <fstream>
#include <sstream>
#include <string>
#include <unordered_map>

namespace {
struct SpefEdge { int a, b; double resistance; };

// Per-net CSR avoids retaining the extraction graph across D_NET records.
double elmore_bound(const std::vector<SpefEdge>& edges, const std::vector<double>& caps, int root,
                    double total_cap, double total_r) {
    const auto count = caps.size();
    if (edges.empty()) return 0;
    if (root < 0 || edges.size()+1 != count) return total_cap*total_r;
    std::vector<size_t> start(count+1, 0);
    for (const auto& e : edges) { ++start[e.a+1]; ++start[e.b+1]; }
    for (size_t i = 1; i <= count; ++i) start[i] += start[i-1];
    auto slot = start;
    std::vector<int> to(2*edges.size());
    std::vector<double> resistance(to.size());
    for (const auto& e : edges) {
        const auto a = slot[e.a]++, b = slot[e.b]++;
        to[a] = e.b; resistance[a] = e.resistance;
        to[b] = e.a; resistance[b] = e.resistance;
    }
    std::vector<int> parent(count, -1), order;
    order.reserve(count);
    std::vector<double> branch(count, 0.0), downstream = caps, delay(count, 0.0);
    parent[root] = root;
    order.push_back(root);
    for (size_t i = 0; i < order.size(); ++i) {
        int a = order[i];
        for (auto k = start[a]; k < start[a+1]; ++k) {
            const int b = to[k];
            if (b == parent[a]) continue;
            if (parent[b] != -1) return total_cap*total_r;
            parent[b] = a;
            branch[b] = resistance[k];
            order.push_back(b);
        }
    }
    if (order.size() != count) return total_cap*total_r;
    for (size_t i = count-1; i > 0; --i) downstream[parent[order[i]]] += downstream[order[i]];
    const double remainder = std::max(0.0, total_cap-downstream[root]);
    double maximum = 0;
    for (size_t i = 1; i < count; ++i) {
        const int a = order[i];
        delay[a] = delay[parent[a]] + branch[a]*(downstream[a]+remainder);
        maximum = std::max(maximum, delay[a]);
    }
    return maximum;
}

bool spef_value(const std::string& token, double& value) {
    const auto first = token.find(':'), last = token.rfind(':');
    if (first != std::string::npos && first == last) return false;
    const auto part = first == std::string::npos ? token : token.substr(first+1, last-first-1);
    try {
        size_t used;
        value = std::stod(part, &used);
        return used == part.size() && std::isfinite(value) && value >= 0.0;
    } catch (const std::exception&) {
        return false;
    }
}
}

extern "C" int evo_read_spef(const char* path, void (*emit)(const char*, double, double)) {
    std::ifstream file(path);
    if (!file) return 1;
    std::unordered_map<std::string, std::string> names;
    std::unordered_map<std::string, int> nodes;
    std::vector<SpefEdge> edges;
    std::vector<double> caps;
    int driver = -1;
    bool ambiguous = false;
    auto find_node = [&](const std::string& terminal) {
        auto added = nodes.emplace(terminal, static_cast<int>(nodes.size()));
        if (added.second) caps.push_back(0.0);
        return added.first->second;
    };
    std::string line, token, name, unit;
    double cscale = 0, rscale = 0, capacitance = 0, resistance = 0;
    enum { none, conn, cap, res } section = none;
    bool name_map = false, saw_net = false;
    while (std::getline(file, line)) {
        std::istringstream row(line);
        if (!(row >> token) || token[0] == '/' || token[0] == '#') continue;
        if (token == "*C_UNIT" || token == "*R_UNIT") {
            double multiplier;
            if (!(row >> multiplier >> unit) || !(multiplier > 0) || !std::isfinite(multiplier)) return 2;
            double factor = 0;
            if (token == "*C_UNIT") {
                if (unit == "F") factor = 1e12;
                else if (unit == "NF") factor = 1e3;
                else if (unit == "PF") factor = 1;
                else if (unit == "FF") factor = 1e-3;
                cscale = multiplier * factor;
            } else {
                if (unit == "OHM") factor = 1;
                else if (unit == "KOHM") factor = 1e3;
                else if (unit == "MOHM") factor = 1e6;
                rscale = multiplier * factor;
            }
            if (!factor) return 2;
        } else if (token == "*NAME_MAP") {
            name_map = true;
        } else if (token == "*D_NET") {
            if (!name.empty() || !(cscale > 0 && rscale > 0) || !(row >> name >> unit) || !spef_value(unit, capacitance)) return 2;
            const auto alias = names.find(name);
            if (alias != names.end()) name = alias->second;
            name_map = false;
            section = none;
            resistance = 0;
            driver = -1;
            ambiguous = false;
        } else if (token == "*END") {
            if (name.empty()) continue;
            double sum_caps = 0;
            for (double x : caps) sum_caps += x;
            const double total = std::max(sum_caps, capacitance);
            const double delay = elmore_bound(edges, caps, ambiguous ? -1 : driver, total, resistance)*rscale*cscale*1e-3;
            if (!std::isfinite(total*cscale) || !std::isfinite(delay)) return 2;
            emit(name.c_str(), total*cscale, delay);
            name.clear();
            nodes.clear();
            edges.clear();
            caps.clear();
            saw_net = true;
        } else if (token == "*PORTS") {
            name_map = false;
        } else if (token == "*RES" || token == "*CAP" || token == "*CONN") {
            section = token == "*RES" ? res : token == "*CAP" ? cap : conn;
        } else if (name_map && token.size() > 1 && token[0] == '*' && token[1] >= '0' && token[1] <= '9') {
            if (!(row >> unit)) return 2;
            names.emplace(token, unit);
        } else if (!name.empty() && section == conn && (token == "*P" || token == "*I")) {
            std::string endpoint, direction;
            if (!(row >> endpoint >> direction)) return 2;
            const int node = find_node(endpoint);
            if ((token == "*P" && direction == "I") || (token == "*I" && direction == "O")) {
                if (driver != -1 && driver != node) ambiguous = true;
                driver = node;
            }
        } else if (!name.empty() && (section == res || section == cap) && token[0] >= '0' && token[0] <= '9') {
            std::string a, b, v;
            double value;
            if (!(row >> a >> b)) return 2;
            if (section == res) {
                if (!(row >> v) || !spef_value(v, value)) return 2;
                const int ix = find_node(a), iy = find_node(b);
                edges.push_back({ix, iy, value});
                resistance += value;
            } else {
                const bool coupling = bool(row >> v);
                if (!spef_value(coupling ? v : b, value)) return 2;
                // The second coupling terminal may be on a neighboring net.
                caps[find_node(a)] += value;
            }
        }
    }
    names.clear();
    names.rehash(0);
    nodes.clear();
    nodes.rehash(0);
    edges.clear(); edges.shrink_to_fit();
    caps.clear(); caps.shrink_to_fit();
    return saw_net && name.empty() ? 0 : 2;
}

extern "C" void evo_sta_parasitics(void* nl, const double* cap, const double* delay) {
    auto& n = *static_cast<evo::TNl*>(nl);
    n.net_extra.assign(cap, cap+n.nnets);
    n.net_delay.assign(delay, delay+n.nnets);
}

extern "C" void evo_sta_cryo_wire(void* nl, double cap_scale, double resistance_scale) {
    auto& n = *static_cast<evo::TNl*>(nl);
    for (double& cap : n.net_extra) cap *= cap_scale;
    for (double& delay : n.net_delay) delay *= cap_scale * resistance_scale;
}

extern "C" void evo_sta_cryo_protect(void* nl, const uint8_t* keep) {
    auto& n = *static_cast<evo::TNl*>(nl);
    n.protected_cells.assign(keep, keep + n.nc);
}

// Bound deterministic path spread by propagating the earliest and latest
// rise/fall paths through the same PVT and parasitic view as setup STA.
extern "C" int evo_sta_pulse_edges(void* lib, void* nl, const int* types, double period,
                                   double uncertainty, double input_slew, double wire_cap,
                                   int count, const int* nets, double* out, double* wns) {
    const auto& library = *static_cast<const evo::TLib*>(lib);
    const auto& graph = *static_cast<const evo::TNl*>(nl);
    const evo::TCons cons{period, uncertainty, input_slew, wire_cap};
    evo::Sta sta;
    sta.prepare(library, graph, cons);
    if (!sta.loop_free) return 1;
    const std::vector<int> type = graph.nc ? std::vector<int>(types, types + graph.nc) : std::vector<int>();
    sta.run(type);
    *wns = sta.wns;
    std::vector<double> early(2 * size_t(graph.nnets), evo::TINF), slew(early.size(), input_slew);
    for (int net : graph.in_ids)
        for (int e = 0; e < 2; ++e) early[2 * net + e] = sta.arr[2 * net + e];
    for (int net : graph.ffq)
        for (int e = 0; e < 2; ++e) {
            early[2 * net + e] = sta.arr[2 * net + e];
            slew[2 * net + e] = sta.slew[2 * net + e];
        }
    for (int c : sta.topo) {
        const int net = graph.out[c];
        const auto& cell = library.cells[type[c]];
        for (int p = 0; p < cell.nin; ++p) {
            const int input = graph.in[c * 6 + p];
            for (int ie = 0; ie < 2; ++ie) {
                const int i = 2 * input + ie;
                if (early[i] == evo::TINF) continue;
                for (int oe = 0; oe < 2; ++oe) {
                    double delay, transition;
                    if (!sta.arc_ds(cell, p, oe, ie, slew[i], sta.Lnet(net), delay, transition)) continue;
                    const double arrival = early[i] + sta.Wnet(input) + delay;
                    const int j = 2 * net + oe;
                    if (arrival < early[j]) { early[j] = arrival; slew[j] = transition; }
                }
            }
        }
    }
    for (int p = 0; p < count; ++p) {
        const int net = nets[p];
        for (int e = 0; e < 2; ++e) {
            const int i = 2 * net + e;
            if (early[i] == evo::TINF || !sta.ok[i]) return 2;
            out[4 * p + e] = early[i] + sta.Wnet(net);
            out[4 * p + 2 + e] = sta.arr[i] + sta.Wnet(net);
        }
    }
    early.clear(); early.shrink_to_fit();
    slew.clear(); slew.shrink_to_fit();
    return 0;
}

// A private library view lets physical derates reuse the same STA without
// retaining signoff-only timing data in the hierarchy or its caches.
extern "C" int evo_sta_physics(void* lib, void* nl, double period, double uncertainty,
                                double input_slew, double wire_cap, const double* comb,
                                const double* flops, double* out) {
    const auto& nominal = *static_cast<const evo::TLib*>(lib);
    evo::TLib corner;
    corner.tabs = nominal.tabs;
    corner.cells = nominal.cells;
    evo::TNl graph = *static_cast<const evo::TNl*>(nl);
    std::unordered_map<uint64_t, int> tables, cells;
    const auto clone = [&](int cell, double factor) {
        if (!std::isfinite(factor) || factor < 1 || factor > 16) return -1;
        const int bin = int(std::ceil(factor * 1000.0 - 1e-9));
        if (bin == 1000) return cell;
        const uint64_t key = (uint64_t(cell) << 32) | unsigned(bin);
        if (const auto found = cells.find(key); found != cells.end()) return found->second;
        const auto scale = [&](int& index) {
            if (index < 0) return;
            const uint64_t k = (uint64_t(index) << 32) | unsigned(bin);
            const auto item = tables.emplace(k, int(corner.tabs.size()));
            if (item.second) {
                evo::TTable table = nominal.tabs[index];
                for (double& delay : table.v) delay *= bin * 0.001;
                corner.tabs.push_back(std::move(table));
            }
            index = item.first->second;
        };
        evo::TCell data = nominal.cells[cell];
        for (auto& arc : data.arc) for (int& table : arc.tab) scale(table);
        for (int& table : data.clkq.tab) scale(table);
        for (int& table : data.su) scale(table);
        const int id = int(corner.cells.size());
        cells.emplace(key, id);
        corner.cells.push_back(data);
        return id;
    };
    for (int i = 0; i < graph.nc; ++i) if ((graph.type[i] = clone(graph.type[i], comb[i])) < 0) return 1;
    for (int i = 0; i < graph.nff; ++i) if ((graph.fftype[i] = clone(graph.fftype[i], flops[i])) < 0) return 1;
    evo::Sta sta;
    sta.prepare(corner, graph, {period, uncertainty, input_slew, wire_cap});
    if (!sta.loop_free) return 2;
    sta.run(graph.type);
    out[0] = sta.wns; out[1] = sta.tns; out[2] = sta.min_period; out[3] = double(sta.ep_slack.size());
    return 0;
}
