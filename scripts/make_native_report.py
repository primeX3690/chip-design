#!/usr/bin/env python3
"""Render docs/NATIVE_KERNEL_RESULTS.md from the JSONL outputs of scripts/native_h2h.py and scripts/scale_native.py."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
rep = ROOT / "benchmarks" / "reports"


def rows(fn):
    p = rep / fn
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()] if p.exists() else []


h2h, scale = rows("h2h_sky130_native.jsonl"), rows("scale_native.jsonl")
out = ["# C++ kernel results (SKY130 HD, same library as the recorded Yosys+ABC numbers)", "",
       "Machine: 1 vCPU / 4 GB sandbox. Every row was verified by the in-repo CEC; Yosys numbers are the *recorded* ones in",
       "`benchmarks/reports/h2h_sky130_v7.jsonl` (best of `yosys_default`, `yosys_area_strong`), not re-run here.", "",
       "## Head-to-head vs recorded Yosys+ABC (area mode, µm²)", "",
       "| design | raw ANDs | C++ flow | Yosys best | vs Yosys | verified | C++ s | previous Python-flow s |", "|---|---:|---:|---:|---:|---|---:|---:|"]
wins = 0
for r in h2h:
    v = r.get("vs_yosys_pct")
    wins += v is not None and v < 0
    out.append(f"| {r['name']} | {r['raw_ands']} | {r['native_cpp']:.1f} | {r['yosys_best'] if r['yosys_best'] else '-'} | "
               f"{'%+.2f%%' % v if v is not None else '-'} | {r['verified']} | {r['native_cpp_s']} | {r.get('python_prev_s') or '-'} |")
if h2h:
    vs = [r["vs_yosys_pct"] for r in h2h if r.get("vs_yosys_pct") is not None]
    out += ["", f"Designs smaller than Yosys: {wins}/{len(vs)}; mean difference {sum(vs) / len(vs):+.2f}%, median {sorted(vs)[len(vs) // 2]:+.2f}%."]
old = {r["name"]: r for r in rows("scale_sky130.jsonl")}
out += ["", "## 50k+ gate scale runs (and the 7k-36k designs measured earlier with the Python flow)", "",
        "Yosys / previous-flow columns are the recorded values from `benchmarks/reports/scale_sky130.jsonl` where that design was run",
        "before. Peak RSS is the process high-water mark, so it accumulates over the rows in run order.", "",
        "| design | raw ANDs | optimized ANDs | cells | area µm² | Yosys recorded | vs Yosys | previous Python flow (µm², s) | verified (method) | flow s | optimize s | map s | remap s | verify s | peak RSS MB |",
        "|---|---:|---:|---:|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---:|"]
for r in scale:
    s = r["stage_s"]
    o = old.get(r["name"], {})
    y = o.get("yosys")
    out.append(f"| {r['name']} | {r['raw_ands']} | {r['opt_ands']} | {r['cells']} | {r['area_um2']:.0f} | {('%.0f' % y) if y else '-'} | "
               f"{('%+.1f%%' % (100 * (r['area_um2'] / y - 1))) if y else '-'} | {('%.0f, %.0f s' % (o['native'], o['native_s'])) if o else '-'} | "
               f"{r['verified']} ({r['verify_method']}) | {r['flow_s']} | {s.get('optimize', 0):.1f} | {s.get('map', 0):.1f} | {s.get('remap', 0):.1f} | {s.get('verify', 0):.1f} | {r['peak_rss_mb']} |")
(ROOT / "docs").mkdir(exist_ok=True)
(ROOT / "docs" / "NATIVE_KERNEL_RESULTS.md").write_text("\n".join(out) + "\n")
print("wrote docs/NATIVE_KERNEL_RESULTS.md")
