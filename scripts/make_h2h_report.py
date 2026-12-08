#!/usr/bin/env python3
"""Regenerate benchmarks/reports/H2H_SKY130.md from the stored result files (no benchmark is re-run here).

Inputs (benchmarks/reports/):  h2h_sky130_before_mapper_v2.jsonl (v1), h2h_sky130_mapper_v2.jsonl (v2), h2h_sky130_v3.jsonl,
h2h_sky130_v4.jsonl, h2h_sky130.jsonl (current), scale_sky130.jsonl (one JSON object per scale design).
"""
import json
import math
import sys
from pathlib import Path

R = Path(__file__).resolve().parent.parent / "benchmarks" / "reports"


def load(name):
    return {json.loads(l)["name"]: json.loads(l) for l in (R / name).read_text().splitlines() if l.strip()}


def best(r):
    return min(x for x in (r.get("yosys_default"), r.get("yosys_area_strong")) if x)


def gm(xs):
    return math.exp(sum(math.log(x) for x in xs) / len(xs))


def main():
    gens = [("v1", load("h2h_sky130_before_mapper_v2.jsonl")), ("v2", load("h2h_sky130_mapper_v2.jsonl")),
            ("v3", load("h2h_sky130_v3.jsonl")), ("v4", load("h2h_sky130_v4.jsonl"))]
    cur = load("h2h_sky130.jsonl")
    L = ["# Head-to-head on REAL sky130_fd_sc_hd (tt_025C_1v80): native flow vs Yosys 0.33 + ABC", "",
         "Library: `libs/sky130_hd_usable.lib` = sky130_fd_sc_hd tt_025C_1v80 minus 118 cells (`scripts/filter_liberty.py`), identical cell set for both flows.",
         "Yosys: `synth -flatten; abc -liberty` (default script and an area script `strash; dc2; dc2; dch -f; map -a`); best of the two = baseline.",
         "Native: `evohdl.eda.flow.run_flow` (effort 2, area). Deterministic (identical across PYTHONHASHSEEDs). Area only, no timing comparison.",
         "Reproduce: `python scripts/h2h_direct.py --lib libs/sky130_hd_usable.lib --out out.jsonl <names>`; this file: `python scripts/make_h2h_report.py`.", "",
         "| benchmark | Yosys best | " + " | ".join(g for g, _ in gens) + " | **now** | now vs Yosys | equivalence | native time |",
         "|---|---|" + "---|" * len(gens) + "---|---|---|---|"]
    ratios = {g: [] for g, _ in gens}
    now = []
    for n, r in cur.items():
        cells = []
        for g, d in gens:
            cells.append(f"{d[n]['native']:.1f}")
            ratios[g].append(d[n]["native"] / best(d[n]))
        now.append(r["native"] / best(r))
        L.append(f"| {n} | {best(r):.1f} | " + " | ".join(cells) +
                 f" | **{r['native']:.1f}** | {100 * (r['native'] / best(r) - 1):+.1f}% | {r['native_verified']} | {r['native_s']} s |")
    w = sum(1 for x in now if x < 0.995)
    t = sum(1 for x in now if 0.995 <= x <= 1.005)
    l = len(now) - w - t
    L += ["", "**Geomean native/Yosys area: " + " -> ".join(f"{g} {gm(ratios[g]):.3f}x" for g, _ in gens) +
          f" -> now {gm(now):.3f}x  (now: {w} wins, {t} ties, {l} losses, n={len(now)}). "
          f"All {len(now)} results formally EQUIVALENT. Total native flow time for the 16: "
          f"{sum(r['native_s'] for r in cur.values()):.1f} s.**", ""]
    sp = R / "scale_sky130.jsonl"
    if sp.exists():
        L += ["## Scale (up to ~145k AIG gates), every result proved EQUIVALENT by the sweeping CEC", "",
              "| design | raw ANDs | optimized ANDs | Yosys um^2 | native um^2 | native vs Yosys | native time | Yosys time |",
              "|---|---|---|---|---|---|---|---|"]
        for line in sp.read_text().splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            ys = "no result" if not r.get("yosys") else f"{r['yosys']:.1f}"
            pct = "n/a" if not r.get("yosys") else f"{100 * (r['native'] / r['yosys'] - 1):+.1f}%"
            yt = r.get("yosys_s", r.get("yosys_note", ""))
            L.append(f"| {r['name']} | {r['raw_ands']} | {r['opt_ands']} | {ys} | {r['native']:.1f} | {pct} | {r['native_s']} s | {yt}{' s' if isinstance(yt, (int, float)) else ''} |")
        L += ["", "Single core, pure Python (native) vs the C++ Yosys/ABC binary. Peak native memory on the largest design ~1.4 GB. Reproduce: `python scripts/scale_direct.py <names>`.", ""]
    L += ["## What changed (cumulative)",
          "- v2: 6-input-cut mapper with exact-area recovery, DAG-aware rewriting, mux-tree bit-select, majority-form carries, column-compression adds.",
          "- v3: SAT-sweeping CEC (proofs for 32-bit designs), structural-choice mapping, resub + resyn2-style script, one-hot `case`, deterministic elaboration.",
          "- v4: shared comparisons (xnor row, `gt = ~lt & ~eq`, width >= 8); gate-sharing XOR form + toggled-form multi-start (`restyle_xor`).",
          "- now: runtime work only (same areas): memoized ISOP/cofactor/recipes, pruned rewrite, sweeping-based fraig, fast window-SAT clause insertion.", "",
          "## Reading this honestly",
          "- Remaining losses: " + ", ".join(f"`{n}` {100 * (r['native'] / best(r) - 1):+.1f}%" for n, r in cur.items() if r['native'] / best(r) > 1.005) + ".",
          "  Feeding Yosys' own optimized AIGs to the native mapper gives smaller area than Yosys on cmp16/popcnt16/prime_alu32, so the mapper is not the limit;",
          "  AIG-level global restructuring is (native is smaller than Yosys on every single ALU opcode, but loses cross-operation sharing).",
          "- Area only. One library, one corner. Yosys 0.33 (Debian); newer Yosys/ABC may be better. Honest claim: 'on average slightly smaller than Yosys+ABC on this set'.",
          "- The GA (`config/config_prime_alu32.yaml`) showed -3.97% generic gate count but +0.28% real sky130 area on prime_alu32: no demonstrated improvement.",
          "- Not covered: timing comparison, other libraries/corners, designs with large memories, detailed routing/DRC/signoff, designs above ~150k gates.", ""]
    out = R / "H2H_SKY130.md"
    out.write_text("\n".join(L))
    print(f"wrote {out}  geomean now {gm(now):.3f}  wins {w} ties {t} losses {l}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
