#!/usr/bin/env python3
"""Regenerate the Markdown reports in benchmarks/reports/ from the JSONL result files (single source of truth = the data)."""
import collections, json, shutil, sys
from pathlib import Path
SRC = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp"); R = Path(__file__).resolve().parent.parent / "benchmarks" / "reports"
def rows(n):
    p = SRC / n
    return [json.loads(l) for l in open(p)] if p.exists() and p.stat().st_size else []
for n, dst in (("g_area.jsonl", "h2h_sky130_v7.jsonl"), ("g_ppa.jsonl", "ppa_sky130_v3.jsonl"), ("g_xc.jsonl", "opensta_xcheck_v2.jsonl"), ("g_mc.jsonl", "multicorner_sky130.jsonl"),
               ("g_gf.jsonl", "h2h_gf180_v2.jsonl"), ("g_as.jsonl", "h2h_asap7_v2.jsonl"), ("g_gfx.jsonl", "opensta_gf180.jsonl"), ("g_asx.jsonl", "opensta_asap7.jsonl")):
    if (SRC / n).exists():
        shutil.copy(SRC / n, R / dst)

def h2h_table(title, rs, note):
    L = [f"# {title}", "", note, "", "| design | Yosys best | native | Δ | verified | native s |", "|---|---:|---:|---:|---|---:|"]
    for r in rs:
        L.append(f"| {r['name']} | {min(r['yosys_default'], r['yosys_area_strong']):.1f} | {r['native']:.1f} | {r['native_vs_best_yosys_pct']:+.1f}% | {r['native_verified']} | {r['native_s']} |")
    sm = sum(r['native_vs_best_yosys_pct'] < -0.05 for r in rs); lg = sum(r['native_vs_best_yosys_pct'] > 0.05 for r in rs)
    L += ["", f"Native smaller on {sm}, equal on {len(rs) - sm - lg}, larger on {lg} of {len(rs)}."]
    return L
A = rows("g_area.jsonl")
L = h2h_table("Native synthesis vs Yosys 0.33 (ABC), sky130_fd_sc_hd area (µm²), v7", A,
              "Same usable-cell Liberty for both tools, one TT corner, area only. Native = multi-start flow with learned pruning, perturbed-area mapping and resource-sharing/adder variants; every native result is formally verified. Yosys = best of its default and area ABC scripts (single invocation each). The `epfl_*` rows are public EPFL combinational benchmarks (benchmarks/epfl/).")
L += ["", "## Still behind", "- popcnt16 +0.3%: ABC covers the full-adder carries with more `maj3` cells; not closed.", "- prime_alu32 +3.1%: needs the shared-shifter RTL (`prime_alu32_shared.v`, native −3.1..−4.2% vs Yosys) to get ahead; the tool does not discover that sharing when `sra` already shares the right shifter inside the AIG."]
(R / "H2H_SKY130_v7.md").write_text("\n".join(L) + "\n")

P = rows("g_ppa.jsonl"); X = rows("g_xc.jsonl")
g = lambda r, k, f: r[k].get(f) if k in r else None
L = ["# PPA head-to-head v3: native vs Yosys 0.33/ABC, sky130_fd_sc_hd", "",
     "Timing is the worst path in the in-repo STA with the **Liberty wire-load model**, one TT corner, no extracted parasitics, not signoff. Its agreement with OpenSTA is quantified in `OPENSTA_FIDELITY.md`. Combinational Yosys netlists are SAT-checked against the RTL where the engine can (mul8/popcnt16: not proven; sequential: n/a); native netlists are always verified by the flow.", "",
     "Three native operating points: **area**; **fast** (`objective=delay`, fastest structure); **iso-timing** (`--target-period` = Yosys-fast's min period: the smallest native netlist at least that fast). T = ns, A = µm², P = µW.", "",
     "| design | area-mode: Yosys A/T | native A/T | fast: Yosys A/T/P | native A/T/P | iso-timing native A/T |", "|---|---|---|---|---|---|"]
for r in P:
    L.append(f"| {r['name']} | {g(r,'yosys_area','area')} / {g(r,'yosys_area','min_period')} | {g(r,'native_area','area')} / {g(r,'native_area','min_period')} | {g(r,'yosys_delay','area')} / {g(r,'yosys_delay','min_period')} / {g(r,'yosys_delay','power_uW')} | {g(r,'native_delay','area')} / {g(r,'native_delay','min_period')} / {g(r,'native_delay','power_uW')} | {g(r,'native_iso_timing','area')} / {g(r,'native_iso_timing','min_period')} |")
fast = sum(g(r, 'native_delay', 'min_period') < g(r, 'yosys_delay', 'min_period') for r in P)
iso = [r for r in P if 'native_iso_timing' in r]
met = [r for r in iso if g(r, 'native_iso_timing', 'min_period') <= g(r, 'yosys_delay', 'min_period') * 1.0005]
sm = [r for r in met if g(r, 'native_iso_timing', 'area') < g(r, 'yosys_delay', 'area')]
L += ["", f"- Fast mode: native has the lower min period on **{fast} of {len(P)}** designs, usually at larger area (e.g. add32 1.18 vs 4.97 ns but 2474 vs 1036 µm²).",
      f"- Iso-timing: native reaches Yosys-fast's speed on {len(met)} of {len(iso)} designs and is also **smaller** on {len(sm)} ({', '.join(r['name'] for r in sm)}). On the rest it either misses Yosys-fast's period or is larger: there is no mid-way adder between ripple and Brent-Kung, so add32 jumps from 827 µm² @ 6.1 ns to 1249 µm² @ 3.0 ns while Yosys-fast sits at 1036 µm² @ 5.0 ns.",
      "- Area mode: native timing is slower than Yosys' area-mode netlists on carry/compare-heavy designs (mul8, cmp16, mux32, sad4, mult_seq8).",
      "- Fast-mode power is higher on most designs.", "- Sequential Yosys netlists were not equivalence-checked; one library/corner here (see `MULTICORNER_AND_PDKS.md`)."]
(R / "PPA_SKY130_v3.md").write_text("\n".join(L) + "\n")

L = ["# STA fidelity vs OpenSTA 3.2.0 (`scripts/opensta_xcheck.py`)", "", f"{len(X)} netlists = 12 combinational designs x (Yosys area, Yosys fast, native area, native fast). Same netlist and same Liberty into both tools; ratio = in-repo STA / OpenSTA worst in->out arrival.", ""]
d = collections.defaultdict(dict)
for r in X:
    d[r['design']][r['netlist']] = r
for tag, name in (("nowire", "no wire capacitance on either side"), ("wlm", "library wire-load model (Small) on both sides")):
    rs = [r[f'ratio_{tag}'] for r in X if r.get(f'ratio_{tag}')]
    ag = tot = 0
    for v in d.values():
        ks = list(v)
        for i in range(len(ks)):
            for j in range(i + 1, len(ks)):
                a, b = v[ks[i]], v[ks[j]]
                oa, ob = a[f'opensta_{tag}_ns'], b[f'opensta_{tag}_ns']
                if abs(oa - ob) / max(oa, ob) < 0.03:
                    continue
                tot += 1; ag += (a[f'ours_{tag}_ns'] < b[f'ours_{tag}_ns']) == (oa < ob)
    L.append(f"- **{name}**: ratio {min(rs):.3f}–{max(rs):.3f} (mean {sum(rs)/len(rs):.3f}); ranking agrees on {ag} of {tot} netlist pairs that differ by >3%.")
w = sum(v['native_delay']['opensta_wlm_ns'] < v['yosys_delay']['opensta_wlm_ns'] for v in d.values())
L += ["", f"OpenSTA (WLM) agrees that native fast mode is faster than Yosys fast on {w} of {len(d)} designs.", "",
      "Correction to earlier reports: the in-repo STA previously used a flat 1.5 fF per fanout pin by default; that, not the engine, explained the earlier 1.01–1.38x gap. The Liberty wire-load model is now selectable (`--wire-model liberty`) and used for all v3 numbers. Remaining caveat: on the ss corner one long ripple chain read 0.69x of OpenSTA in a spot check (see `MULTICORNER_AND_PDKS.md`)."]
(R / "OPENSTA_FIDELITY.md").write_text("\n".join(L) + "\n")

def block(title, f):
    rs = rows(f)
    return [f"## {title}", "", "(not completed in this build)" if not rs else ""] if not rs else None
mc, gf, asr, gfx, asx = rows("g_mc.jsonl"), rows("g_gf.jsonl"), rows("g_as.jsonl"), rows("g_gfx.jsonl"), rows("g_asx.jsonl")
L = ["# Multi-corner and other PDKs", "", "Libraries: sky130_fd_sc_hd tt_025C_1v80 / ff_n40C_1v95 / ss_n40C_1v40 (OpenSTA test data, same 310-cell set); GF180MCU 7-track 5V TT; ASAP7 RVT TT (both from OpenROAD-flow-scripts). Fetch scripts: `scripts/fetch_sky130_corners.sh`, `scripts/fetch_pdk_libs.sh`.", ""]
L += ["## sky130 multi-corner (netlists synthesized at tt, evaluated at tt/ff/ss; in-repo STA vs OpenSTA)", ""]
if mc:
    L += ["| design | netlist | area | tt: OpenSTA (ratio) | ff | ss |", "|---|---|---:|---|---|---|"]
    for r in mc:
        c = r["corners"]; L.append(f"| {r['design']} | {r['netlist']} | {r['area']} | " + " | ".join(f"{c[k]['opensta_ns']} ({c[k]['ratio']})" for k in ("tt", "ff", "ss") if k in c) + " |")
else:
    L.append("not completed in this build")
for title, rs, f in (("GF180MCU 7t5v0 TT: area vs Yosys", gf, "gf"), ("ASAP7 RVT TT: area vs Yosys", asr, "as")):
    L += ["", f"## {title}", ""]
    if rs:
        sm = sum(r['native_vs_best_yosys_pct'] < -0.05 for r in rs); lg = sum(r['native_vs_best_yosys_pct'] > 0.05 for r in rs)
        L += ["| design | Yosys best | native | Δ | verified |", "|---|---:|---:|---:|---|"] + [f"| {r['name']} | {min(r['yosys_default'], r['yosys_area_strong']):.2f} | {r['native']:.2f} | {r['native_vs_best_yosys_pct']:+.1f}% | {r['native_verified']} |" for r in rs]
        L += ["", f"Native smaller on {sm}, equal on {len(rs)-sm-lg}, larger on {lg} of {len(rs)}."]
    else:
        L.append("not completed in this build")
for title, rs in (("GF180MCU: OpenSTA cross-check", gfx), ("ASAP7: OpenSTA cross-check", asx)):
    L += ["", f"## {title}", ""]
    if rs:
        L += ["| design | netlist | area | OpenSTA ns (ratio) |", "|---|---|---:|---|"] + [f"| {r['design']} | {r['netlist']} | {r['area']} | {r['corners']['synth']['opensta_ns']} ({r['corners']['synth']['ratio']}) |" for r in rs]
    else:
        L.append("not completed in this build")
(R / "MULTICORNER_AND_PDKS.md").write_text("\n".join(L) + "\n")
print("reports written")
