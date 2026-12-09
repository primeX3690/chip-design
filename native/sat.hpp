// sat.hpp -- compact CDCL SAT solver (two watched literals, VSIDS, phase saving, first-UIP learning, Luby restarts).
// Literal encoding: lit = 2*var + sign (sign 1 = negated). Variables are 0-based.
#pragma once
#include <algorithm>
#include <cstdint>
#include <vector>

namespace evo {

class Sat {
public:
    enum Result { UNSAT = 0, SAT = 1, UNKNOWN = 2 };
    explicit Sat(int nvars = 0) { grow(nvars); }

    int new_var() { grow(nv + 1); return nv - 1; }
    void grow(int n) {
        if (n <= nv) return;
        nv = n;
        assign.resize(nv, -1); level.resize(nv, 0); reason.resize(nv, -1);
        activity.resize(nv, 0.0); phase.resize(nv, 0); seen.resize(nv, 0); heap_pos.resize(nv, -1);
        watches.resize(2 * (size_t)nv);
        for (int v = (int)order_heap.size(); v < nv; v++) heap_insert(v);
    }
    // returns false if the clause makes the instance trivially UNSAT
    bool add_clause(std::vector<int> lits) {
        if (!ok) return false;
        std::sort(lits.begin(), lits.end());
        std::vector<int> c;
        for (size_t i = 0; i < lits.size(); i++) {
            if (i && lits[i] == lits[i - 1]) continue;
            if (i && lits[i] == (lits[i - 1] ^ 1)) return true;           // tautology
            int val = value(lits[i]);
            if (val == 1 && level[lits[i] >> 1] == 0) return true;
            if (val == 0 && level[lits[i] >> 1] == 0) continue;
            c.push_back(lits[i]);
        }
        if (c.empty()) { ok = false; return false; }
        if (c.size() == 1) {
            if (value(c[0]) == 0) { ok = false; return false; }
            if (value(c[0]) < 0) { enqueue(c[0], -1); if (propagate() >= 0) { ok = false; return false; } }
            return true;
        }
        attach(c, false);
        return true;
    }
    // conflict_limit < 0 : unlimited
    Result solve(long conflict_limit = -1) {
        if (!ok) return UNSAT;
        long conflicts = 0;
        long restart_n = 0;
        while (true) {
            long budget = 100 * luby(2.0, restart_n++);
            long local = 0;
            while (true) {
                int confl = propagate();
                if (confl >= 0) {
                    conflicts++; local++;
                    if (decision_level() == 0) { ok = false; return UNSAT; }
                    std::vector<int> learnt; int bt;
                    analyze(confl, learnt, bt);
                    cancel_until(bt);
                    if (learnt.size() == 1) enqueue(learnt[0], -1);
                    else { int ci = attach(learnt, true); enqueue(learnt[0], ci); }
                    var_decay();
                    if (conflict_limit >= 0 && conflicts >= conflict_limit) { cancel_until(0); return UNKNOWN; }
                } else {
                    if (local >= budget) { cancel_until(0); break; }
                    int v = pick_branch();
                    if (v < 0) return SAT;
                    trail_lim.push_back((int)trail.size());
                    enqueue(2 * v + (phase[v] ? 0 : 1), -1);
                }
            }
        }
    }
    int model_value(int var) const { return assign[var]; }
    int nvars() const { return nv; }

private:
    struct Watch { int clause; int blocker; };
    int nv = 0;
    bool ok = true;
    std::vector<int8_t> assign;                  // -1 unassigned, 0 false, 1 true (per variable)
    std::vector<int> level, reason;
    std::vector<double> activity; double var_inc = 1.0;
    std::vector<uint8_t> phase, seen;
    std::vector<int> trail, trail_lim;
    size_t qhead = 0;
    std::vector<std::vector<Watch>> watches;
    std::vector<std::vector<int>> clauses;
    std::vector<int> order_heap, heap_pos;

    int decision_level() const { return (int)trail_lim.size(); }
    int value(int lit) const {                     // 1 true, 0 false, -1 undef
        int a = assign[lit >> 1];
        return a < 0 ? -1 : (a ^ (lit & 1));
    }
    static double luby(double y, long x) {
        long size = 1, seq = 0;
        while (size < x + 1) { seq++; size = 2 * size + 1; }
        while (size - 1 != x) { size = (size - 1) >> 1; seq--; x = x % size; }
        double r = 1; for (long i = 0; i < seq; i++) r *= y;
        return r;
    }
    int attach(const std::vector<int>& c, bool) {
        clauses.push_back(c);
        int ci = (int)clauses.size() - 1;
        watches[c[0] ^ 1].push_back({ci, c[1]});
        watches[c[1] ^ 1].push_back({ci, c[0]});
        return ci;
    }
    void enqueue(int lit, int from) {
        int v = lit >> 1;
        assign[v] = (int8_t)((lit & 1) ? 0 : 1);
        level[v] = decision_level(); reason[v] = from;
        trail.push_back(lit);
    }
    int propagate() {
        int confl = -1;
        while (qhead < trail.size()) {
            int p = trail[qhead++];
            std::vector<Watch>& ws = watches[p];
            size_t i = 0, j = 0;
            while (i < ws.size()) {
                Watch w = ws[i++];
                if (value(w.blocker) == 1) { ws[j++] = w; continue; }
                std::vector<int>& c = clauses[w.clause];
                int false_lit = p ^ 1;
                if (c[0] == false_lit) std::swap(c[0], c[1]);
                int first = c[0];
                if (first != w.blocker && value(first) == 1) { ws[j++] = {w.clause, first}; continue; }
                bool found = false;
                for (size_t k = 2; k < c.size(); k++) {
                    if (value(c[k]) != 0) {
                        std::swap(c[1], c[k]);
                        watches[c[1] ^ 1].push_back({w.clause, first});
                        found = true; break;
                    }
                }
                if (found) continue;
                ws[j++] = {w.clause, first};
                if (value(first) == 0) {
                    confl = w.clause; qhead = trail.size();
                    while (i < ws.size()) ws[j++] = ws[i++];
                } else enqueue(first, w.clause);
            }
            ws.resize(j);
            if (confl >= 0) break;
        }
        return confl;
    }
    void analyze(int confl, std::vector<int>& learnt, int& bt) {
        learnt.assign(1, 0);
        int pathC = 0, p = -1;
        int idx = (int)trail.size() - 1;
        do {
            std::vector<int>& c = clauses[confl];
            for (size_t k = (p == -1 ? 0 : 1); k < c.size(); k++) {
                int q = c[k], v = q >> 1;
                if (!seen[v] && level[v] > 0) {
                    bump(v); seen[v] = 1;
                    if (level[v] >= decision_level()) pathC++;
                    else learnt.push_back(q);
                }
            }
            while (!seen[trail[idx--] >> 1]) {}
            p = trail[idx + 1];
            confl = reason[p >> 1];
            seen[p >> 1] = 0;
            pathC--;
            if (pathC > 0 && confl >= 0) {
                // make sure the implied literal sits at position 0 of its reason clause
                std::vector<int>& rc = clauses[confl];
                if (rc[0] != p) { for (size_t k = 1; k < rc.size(); k++) if (rc[k] == p) { std::swap(rc[0], rc[k]); break; } }
            }
        } while (pathC > 0);
        learnt[0] = p ^ 1;
        // clear seen
        for (size_t k = 1; k < learnt.size(); k++) seen[learnt[k] >> 1] = 0;
        // backtrack level = max level among learnt[1..]; put it at position 1
        if (learnt.size() == 1) bt = 0;
        else {
            size_t mi = 1;
            for (size_t k = 2; k < learnt.size(); k++) if (level[learnt[k] >> 1] > level[learnt[mi] >> 1]) mi = k;
            std::swap(learnt[1], learnt[mi]);
            bt = level[learnt[1] >> 1];
        }
    }
    void cancel_until(int lvl) {
        if (decision_level() <= lvl) return;
        for (int i = (int)trail.size() - 1; i >= trail_lim[lvl]; i--) {
            int v = trail[i] >> 1;
            phase[v] = (uint8_t)assign[v];
            assign[v] = -1; reason[v] = -1;
            if (heap_pos[v] < 0) heap_insert(v);
        }
        trail.resize(trail_lim[lvl]); trail_lim.resize(lvl); qhead = trail.size();
    }
    // ---- VSIDS heap
    bool hless(int a, int b) const { return activity[a] > activity[b]; }
    void heap_up(int i) {
        int x = order_heap[i];
        while (i > 0) { int p = (i - 1) >> 1; if (!hless(x, order_heap[p])) break; order_heap[i] = order_heap[p]; heap_pos[order_heap[i]] = i; i = p; }
        order_heap[i] = x; heap_pos[x] = i;
    }
    void heap_down(int i) {
        int x = order_heap[i]; int n = (int)order_heap.size();
        while (true) {
            int c = 2 * i + 1; if (c >= n) break;
            if (c + 1 < n && hless(order_heap[c + 1], order_heap[c])) c++;
            if (!hless(order_heap[c], x)) break;
            order_heap[i] = order_heap[c]; heap_pos[order_heap[i]] = i; i = c;
        }
        order_heap[i] = x; heap_pos[x] = i;
    }
    void heap_insert(int v) { heap_pos[v] = (int)order_heap.size(); order_heap.push_back(v); heap_up(heap_pos[v]); }
    int heap_pop() {
        int x = order_heap[0]; int last = order_heap.back(); order_heap.pop_back(); heap_pos[x] = -1;
        if (!order_heap.empty()) { order_heap[0] = last; heap_pos[last] = 0; heap_down(0); }
        return x;
    }
    void bump(int v) {
        if ((activity[v] += var_inc) > 1e100) { for (double& a : activity) a *= 1e-100; var_inc *= 1e-100; }
        if (heap_pos[v] >= 0) heap_up(heap_pos[v]);
    }
    void var_decay() { var_inc *= (1.0 / 0.95); }
    int pick_branch() {
        while (!order_heap.empty()) { int v = heap_pop(); if (assign[v] < 0) return v; }
        return -1;
    }
};

}  // namespace evo
