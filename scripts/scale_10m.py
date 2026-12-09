#!/usr/bin/env python3
"""
scale_10m.py -- low-memory 10M-gate streaming benchmark (hierarchical SoC tile array and flat partitioned multiplier).

    python scripts/scale_10m.py --gates 10000000                      # both designs, 10M AND nodes each
    python scripts/scale_10m.py --gates 10000000 --design multiplier --jobs 8
    python scripts/scale_10m.py --gates 1000000 --design soc --out build/soc.v

Blocks are generated straight into the C++ packed arena (13.7 B/node), hashed, synthesised ONLY when new (all middle row-blocks of the array
multiplier and all SoC tiles are identical), proven (SAT, C++ sweeper) against their own AIG, written as modules of a hierarchical Verilog
netlist, and freed. Peak RSS therefore follows the block size and the number of unique blocks, not the gate count.
Verification printed per run:
  block_lec         every unique block: AIG == mapped netlist (SAT)                         [formal]
  end_to_end_sim    the complete hierarchical composition evaluated bit-parallel on random vectors against INTEGER ARITHMETIC
                    (a*b for the multiplier, a*b+c for MAC tiles) -- wiring check, not a proof [simulation]
  net_audit         every boundary net driven exactly once and never read before it is driven   [structural]
For a formal proof of the stitching on <= ~1M ANDs use `scripts/bench_scale.py` (cut-point LEC over the flat AIG).
Exit code 1 if any block proof fails, the simulation fails, or the RSS / runtime targets are missed (--max-rss-mb, --max-seconds).
"""
import argparse, json, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gates", type=int, default=10_000_000)
    ap.add_argument("--design", choices=["both", "soc", "multiplier"], default="both")
    ap.add_argument("--block-ands", type=int, default=60000, help="AND nodes per generated block")
    ap.add_argument("--jobs", type=int, default=1, help="reserved for parallel unique-block synthesis (unique blocks are few)")
    ap.add_argument("--vectors", type=int, default=64)
    ap.add_argument("--effort", type=int, default=1)
    ap.add_argument("--lib", default=str(ROOT / "libs" / "sky130_hd_usable.lib"))
    ap.add_argument("--out", default=None, help="hierarchical Verilog output (default build/scale10m_<design>.v)")
    ap.add_argument("--max-rss-mb", type=float, default=1500.0)
    ap.add_argument("--max-seconds", type=float, default=300.0)
    a = ap.parse_args()
    from evohdl.eda import streaming
    from evohdl.eda.liberty import load_liberty
    lib = load_liberty(a.lib)
    designs = ["soc", "multiplier"] if a.design == "both" else [a.design]
    (ROOT / "build").mkdir(exist_ok=True)
    rows, bad = [], False
    for d in designs:
        out = a.out if a.out and len(designs) == 1 else str(ROOT / "build" / f"scale10m_{d}.v")
        print(f"[{d}] target {a.gates:,} AND nodes ...", flush=True)
        r = streaming.run_streaming(d, a.gates, lib, block_ands=a.block_ands, effort=a.effort, vectors=a.vectors, out_path=out, log=lambda s: print(s, flush=True))
        r["rss_ok"] = r["peak_rss_mb"] < a.max_rss_mb; r["time_ok"] = r["seconds"] < a.max_seconds
        rows.append(r)
        ok = r["block_lec"] == "EQUIVALENT" and r["end_to_end_sim"] == "PASS" and r["net_audit"]["multi_driven"] == 0 and r["net_audit"]["undriven_read"] == 0
        bad |= not (ok and r["rss_ok"] and r["time_ok"])
        print(f"[{d}] AND nodes {r['and_nodes']:,} | instances {r['instances']:,} | unique modules {r['unique_modules']} | unique cells {r['unique_cells']:,}")
        print(f"[{d}] PEAK_RSS_MB={r['peak_rss_mb']}  (target < {a.max_rss_mb:.0f}: {'PASS' if r['rss_ok'] else 'FAIL'})   RUNTIME_S={r['seconds']}  (target < {a.max_seconds:.0f}: {'PASS' if r['time_ok'] else 'FAIL'})")
        print(f"[{d}] CUTPOINT_LEC={r['cutpoint_lec']}   block_lec={r['block_lec']}  end_to_end_sim={r['end_to_end_sim']} ({r['sim_vectors']} vectors)  net_audit={r['net_audit']}")
        print(f"[{d}] stages {r['stage_seconds']}  verilog {r['verilog_bytes'] / 1e6:.1f} MB -> {r['out']}", flush=True)
    (ROOT / "benchmarks" / "scale_10m_results.json").write_text(json.dumps(rows, indent=1))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
