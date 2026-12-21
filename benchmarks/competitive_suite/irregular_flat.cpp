// Benchmark input generation, AIGER ingestion and cover checks for the native mapper.
#include "map.hpp"

#include <cstdio>
#include <fstream>
#include <iostream>
#include <stdexcept>

namespace {
constexpr int lanes = 8192;
constexpr uint32_t seed = 0x6e624eb7;

uint32_t random_word(uint32_t& state) {
    state = (state >> 1) ^ ((state & 1u) ? 0x80200003u : 0u);
    uint32_t word = state ^ (state >> 16);
    word *= 0x7feb352du;
    word = (word ^ (word >> 15)) * 0x846ca68bu;
    return word ^ (word >> 16);
}

void put_delta(std::ostream& out, unsigned delta) {
    while (delta >= 128) {
        out.put(static_cast<char>((delta & 127) | 128));
        delta >>= 7;
    }
    out.put(static_cast<char>(delta));
}

unsigned get_delta(std::istream& in) {
    unsigned delta = 0;
    for (int shift = 0; shift <= 28; shift += 7) {
        const int byte = in.get();
        if (byte == EOF) break;
        if (shift == 28 && byte > 15) break;
        delta |= static_cast<unsigned>(byte & 127) << shift;
        if (!(byte & 128)) return delta;
    }
    throw std::runtime_error("invalid AIGER delta");
}

int live_ands(const evo::Aig& graph) {
    std::vector<uint8_t> live(graph.size());
    for (int lit : graph.outs) live[lit >> 1] = 1;
    int count = 0;
    for (int v = graph.size() - 1; v > graph.ni; --v) {
        if (!live[v]) continue;
        ++count;
        live[graph.f0[v] >> 1] = live[graph.f1[v] >> 1] = 1;
    }
    return count;
}

void write_aiger(const evo::Aig& graph, const char* path) {
    std::ofstream out(path, std::ios::binary);
    out.exceptions(std::ios::badbit | std::ios::failbit);
    out << "aig " << graph.size() - 1 << ' ' << graph.ni << " 0 "
        << graph.outs.size() << ' ' << graph.tcount << '\n';
    for (int lit : graph.outs) out << lit << '\n';
    for (int v = graph.ni + 1; v < graph.size(); ++v) {
        put_delta(out, 2 * v - graph.f1[v]);
        put_delta(out, graph.f1[v] - graph.f0[v]);
    }
    out.close();
}

evo::Aig read_aiger(const char* path, int target) {
    std::ifstream in(path, std::ios::binary);
    std::string format;
    int vars, inputs, latches, outputs, ands;
    if (!(in >> format >> vars >> inputs >> latches >> outputs >> ands)
        || in.get() != '\n' || format != "aig" || inputs != lanes || outputs != lanes
        || latches != 0 || ands != target || vars != lanes + target)
        throw std::runtime_error("unexpected AIGER header");
    evo::Aig graph;
    graph.reserve(vars + 1);
    graph.release_strash();  // The generator already produced a canonical AIG.
    for (int i = 0; i < inputs; ++i) graph.new_input();
    for (int i = 0; i < outputs; ++i) {
        int lit;
        if (!(in >> lit) || in.get() != '\n' || lit < 2 || lit > 2 * vars + 1)
            throw std::runtime_error("invalid AIGER output");
        graph.outs.push_back(lit);
    }
    for (int v = inputs + 1; v <= vars; ++v) {
        const auto first = get_delta(in);
        const auto second = get_delta(in);
        if (!first || first >= 2u * v || !second || second >= 2u * v - first - 1)
            throw std::runtime_error("invalid AIGER fanins");
        const int high = 2 * v - first;
        graph.f0.push_back(high - second);
        graph.f1.push_back(high);
    }
    if (in.peek() != EOF) throw std::runtime_error("unexpected trailing data");
    graph.tcount = ands;
    return graph;
}

// Traverse the realized cover from all outputs. Check its topology and simulate each
// reached cell using the reference bits at its fanins, proceeding towards the inputs.
int check_cover(const evo::Aig& graph, const evo::MapResult& mapped,
                const uint64_t* truth, const int* pin_counts, int num_cells) {
    std::vector<uint64_t> value(graph.size());
    uint32_t state = seed ^ 0xac160223u;
    for (int v = 1; v <= graph.ni; ++v) {
        const uint64_t high = random_word(state);
        value[v] = (high << 32) | random_word(state);
    }
    const auto eval = [&](int lit) { return value[lit >> 1] ^ (0ull - (lit & 1)); };
    for (int v = graph.ni + 1; v < graph.size(); ++v)
        value[v] = eval(graph.f0[v]) & eval(graph.f1[v]);

    std::vector<uint8_t> seen(2 * graph.size());
    std::vector<int> pending = graph.outs;
    int cells = 0;
    while (!pending.empty()) {
        const int lit = pending.back();
        pending.pop_back();
        if (lit < 2 || seen[lit]) continue;
        seen[lit] = 1;
        const auto& choice = mapped.choice[lit];
        if (choice.kind == evo::C_LEAF && lit <= 2 * graph.ni && !(lit & 1)) continue;
        uint64_t actual = 0;
        if (choice.kind == evo::C_INV) {
            if (choice.nf != 1 || choice.fin[0] != (lit ^ 1)
                || mapped.choice[lit ^ 1].kind == evo::C_INV)
                throw std::runtime_error("invalid mapped inverter");
            actual = ~eval(choice.fin[0]);
            ++cells;
        } else {
            for (int pin = 0; pin < choice.nf; ++pin)
                if (choice.fin[pin] < 0 || (choice.fin[pin] >> 1) >= (lit >> 1))
                    throw std::runtime_error("invalid mapped cut order");
            if (choice.kind == evo::C_CELL && choice.cell >= 0 && choice.cell < num_cells
                && choice.nf == pin_counts[choice.cell] && choice.nf <= 6 && choice.nf >= 2) {
                for (int row = 0; row < (1 << choice.nf); ++row) {
                    if (!((truth[choice.cell] >> row) & 1)) continue;
                    uint64_t mask = ~0ull;
                    for (int pin = 0; pin < choice.nf; ++pin)
                        mask &= eval(choice.fin[pin] ^ (1 ^ ((row >> pin) & 1)));
                    actual |= mask;
                }
                ++cells;
            } else if (choice.kind == evo::C_WIRE && choice.nf == 1) {
                actual = eval(choice.fin[0]);
            } else if (choice.kind == evo::C_CONST && choice.nf == 0) {
                actual = choice.cell ? ~0ull : 0;
            } else {
                throw std::runtime_error("invalid mapped cell");
            }
        }
        if (actual != eval(lit)) throw std::runtime_error("mapped cover simulation mismatch");
        pending.insert(pending.end(), choice.fin, choice.fin + choice.nf);
    }
    return cells;
}
}  // namespace

extern "C" int irregular_generate(const char* path, int target) {
    try {
        evo::Aig graph;
        graph.reserve(target + lanes + 1);
        std::vector<int> taps(lanes);
        for (auto& lit : taps) lit = graph.new_input();
        uint32_t state = seed;
        int feedback = 0, crossbar = 0, full_adders = 0, tail = 0;
        while (graph.tcount < static_cast<unsigned>(target)) {
            const int remaining = target - graph.tcount;
            const int op = random_word(state) % 3;
            const int i = random_word(state) % lanes;
            const int j = random_word(state) % lanes;
            const int k = random_word(state) % lanes;
            if (i == j || i == k || j == k) continue;
            const int a = taps[i], carry_in = taps[j];
            const uint32_t route = random_word(state);
            const int b = ((route & 7) == 0 ? 2 * (1 + (route >> 3) % (graph.size() - 1))
                                           : taps[k]) ^ ((route >> 31) & 1u);
            const int mark = graph.checkpoint();
            int sum, carry = carry_in, expected;
            if (remaining < 3) {
                sum = graph.AND(a, b);
                expected = 1;
            } else if (op == 0 || (op == 2 && remaining < 7)) {
                sum = graph.XOR(a, b);
                expected = 3;
            } else if (op == 1) {
                sum = graph.MUX(carry_in, a, b);
                expected = 3;
            } else {
                const int propagate = graph.XOR(a, b);
                sum = graph.XOR(propagate, carry_in);
                const int generate = graph.AND(a, b);
                const int carry_prop = graph.AND(propagate, carry_in);
                carry = graph.OR(generate, carry_prop);
                // The carry reuses one AND from each of the two XORs.
                expected = 7;
            }
            if (graph.size() - mark != expected) {
                graph.rollback(mark);
                continue;
            }
            taps[i] = sum;
            taps[j] = carry;
            if (expected == 1) ++tail;
            else if (expected == 7) ++full_adders;
            else if (op == 1) ++crossbar;
            else ++feedback;
        }
        graph.outs = std::move(taps);
        if (live_ands(graph) != target) throw std::runtime_error("unreachable input ANDs");
        if (target >= 1000 && !(feedback && crossbar && full_adders))
            throw std::runtime_error("incomplete workload mix");
        const auto depth = graph.depth();
        write_aiger(graph, path);
        std::cout << "{\"and_nodes\":" << target << ",\"live_and_nodes\":" << target
                  << ",\"depth\":" << depth << ",\"inputs\":" << graph.ni
                  << ",\"outputs\":" << graph.outs.size() << ",\"modules\":1,\"instances\":0"
                  << ",\"seed\":" << seed << ",\"xor_feedback_ops\":" << feedback
                  << ",\"crossbar_mux_ops\":" << crossbar << ",\"full_adders\":" << full_adders
                  << ",\"tail_ands\":" << tail << "}" << std::endl;
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << std::endl;
        return 1;
    }
}

extern "C" evo::Aig* irregular_load(const char* path, int target) {
    try {
        auto graph = read_aiger(path, target);
        if (live_ands(graph) != target) throw std::runtime_error("unreachable input ANDs");
        return new evo::Aig(std::move(graph));
    } catch (const std::exception& error) {
        std::cerr << error.what() << std::endl;
        return nullptr;
    }
}

extern "C" int irregular_check(const evo::Aig* graph, const evo::MapResult* mapped,
                               const uint64_t* truth, const int* pin_counts, int num_cells) {
    try {
        return check_cover(*graph, *mapped, truth, pin_counts, num_cells);
    } catch (const std::exception& error) {
        std::cerr << error.what() << std::endl;
        return -1;
    }
}
