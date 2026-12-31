#!/usr/bin/env python3
"""Run the EvoHDL v15 hierarchical or zero-deduplication capacity benchmark."""
import argparse
import json
import math
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from distributed import macro
from distributed.master import Master, PROFILES, measure_sizes, print_soc_summary
from evohdl.eda import native_hier


def gate_count(value):
    try:
        number = Decimal(value)
        if number.is_finite() and number >= 1 and number == number.to_integral_value():
            return int(number)
    except InvalidOperation:
        pass
    raise argparse.ArgumentTypeError("expected a positive integer gate count")


def permute(items, index):
    available = list(items)
    order = []
    while available:
        index, at = divmod(index, len(available))
        order.append(available.pop(at))
    return order


def benchmark_design(gates, irregular, unique_tiles, tile_ands, region_tiles, seed):
    if irregular:
        # The irregular generator removes dead logic. Reserve 5% headroom and check the measured count.
        design = macro.irregular_soc((gates * 105 + 99) // 100, tile_ands, seed=seed)
        design.update(name=f"v15_irregular_{gates}", irregular=True, macro={"target": 0})
    else:
        members = macro.default_soc(1)["members"]
        base = list(members)[:8]
        # A common body gives each macro roughly 310k measured ANDs. Order distinguishes macro types.
        common = base + ["alu_a", "alu_b", "alu_c", "ctl_d", "ctl_e"]
        permutations = math.factorial(len(base))
        variants = []
        for index in range(unique_tiles):
            variant = permute(base, index % permutations)
            if index >= permutations:
                name = f"variant_{index // permutations}"
                members.setdefault(name, {"kind": "irregular", "ands": 5000, "seed": seed + index // permutations, "ni": 64, "nout": 64})
                variant.append(name)
            variants.append(common + variant)
        sizes = measure_sizes(members)
        weights = [sum(sizes[name] for name in unit) for unit in variants]
        cycle_and = sum(weights)
        cycles, remainder = divmod(gates, cycle_and)
        cycles = max(cycles, 1)
        blocks = [{"units": variants, "repeat": cycles}]
        partial = 0
        if cycles * cycle_and < gates:
            for i, weight in enumerate(weights, 1):
                partial += weight
                if partial >= remainder:
                    blocks.append({"units": variants[:i], "repeat": 1})
                    break
        design = {"name": f"v15_hierarchical_{gates}", "members": members, "blocks": blocks, "sizes": sizes,
                  "macro": {"min": 1, "target": 1, "max": 500_000}}
    design["region_tiles"] = region_tiles
    return design


def benchmark_summary(result, target, expected_unique, region_cell_limit=20_000_000):
    soc, total, timing, cluster = (result[k] for k in ("soc", "totals", "global", "cluster"))
    worker_rss = max(cluster["worker_peak_rss_mb"].values(), default=0)
    checks = {
        "gates": total["and_nodes"] >= target,
        "master_rss": 0 < cluster["master_peak_rss_mb"] < 500,
        "worker_rss": 0 < worker_rss < 300,
        "l2_cells": total["l2_cells"] < region_cell_limit,
        "lec": result["lec"]["status"] == "EQUIVALENT",
        "unique_tiles": soc["unique_tiles"] == (soc["total_tiles"] if soc["irregular"] else expected_unique),
    }
    return {
        "design": result["design"], "requested_ands": target, "and_nodes": total["and_nodes"], "checks": checks,
        "tiles": soc["total_tiles"], "unique_tiles": soc["unique_tiles"], "regions": soc["regions"],
        "unique_regions": soc["unique_regions"], "master_peak_rss_mb": cluster["master_peak_rss_mb"],
        "worker_peak_rss_mb": cluster["worker_peak_rss_mb"], "seconds": cluster["seconds"],
        "l1_cells": total["l1_cells"], "l1_reduction_pct": total["ilm_reduction_pct"],
        "l2_cells": total["l2_cells"], "l2_reduction_pct": total["l2_reduction_pct"],
        "lec": result["lec"]["tiers"], "lec_status": result["lec"]["status"], "catalog_bytes": timing["catalog_bytes"],
        "global_wns_ns": timing["global_wns_ns"], "dirty_macro_tiles": timing["dirty_modules"],
        "dirty_macro_cells": timing["dirty_cells"], "tile_seconds": cluster["seconds_tiles"],
        "finish_seconds": cluster["seconds_finish"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gates", type=gate_count, help="default 10 billion, or 100 million with --irregular")
    parser.add_argument("--irregular", action="store_true")
    parser.add_argument("--unique-tiles", type=gate_count, default=64)
    parser.add_argument("--tile-ands", type=gate_count, default=74_000, help="irregular generator target per tile")
    parser.add_argument("--region-tiles", type=int, choices=range(1, 33), default=32, metavar="1..32")
    parser.add_argument("--workers", type=int, default=4, help="local processes, or 0 for external workers")
    parser.add_argument("--master-bind", default="127.0.0.1:0")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--profile", choices=PROFILES, default="fast")
    parser.add_argument("--period", type=float, default=8.)
    parser.add_argument("--timeout", type=float, default=14_400.)
    parser.add_argument("--worker-cache")
    parser.add_argument("--shared-dir")
    parser.add_argument("--s3-sync")
    parser.add_argument("--store", type=Path)
    parser.add_argument("--lib")
    parser.add_argument("--no-global-size", action="store_true")
    parser.add_argument("--triple-win", action="store_true", help="enable bounded post-map sizing on each native worker tile")
    parser.add_argument("--ilm-only", action="store_true", help="retain ILMs and certificates in the master store")
    parser.add_argument("--json", type=Path, help="write the benchmark summary")
    args = parser.parse_args(argv)
    if args.workers < 0 or args.period <= 0 or args.timeout <= 0:
        parser.error("workers must be nonnegative and period and timeout must be positive")
    if not native_hier.regions_available():
        parser.error("the v15 benchmark requires a native kernel built from this checkout")
    gates = args.gates or (100_000_000 if args.irregular else 10_000_000_000)
    store = args.store or ROOT / "build" / "cluster" / ("irregular-v15.evt" if args.irregular else "hier-v15.evt")
    store.resolve().parent.mkdir(parents=True, exist_ok=True)
    design = benchmark_design(gates, args.irregular, args.unique_tiles, args.tile_ands, args.region_tiles, args.seed)
    params = {**PROFILES[args.profile], "period": args.period, "freq_mhz": 1000. / args.period,
              "lec": 1, "global_size": int(not args.no_global_size), "global_cache_mb": 48, "evict": 1,
              "greedy_polish": args.profile != "fast"}
    if args.triple_win:
        params["triple_win"] = 1
    host, port = args.master_bind.rsplit(":", 1)
    key = os.environ.get("EVOHDL_CLUSTER_KEY")

    def progress(event):
        if event["phase"] == "finish" or event["done"] == event["total"] or event["done"] % max(1, event["total"] // 20) == 0:
            print(f"{event['phase']} {event['done']}/{event['total']}", flush=True)

    master = Master(design, str(store), params=params, host=host, port=int(port), authkey=bytes.fromhex(key) if key else None,
                    lib_path=args.lib, worker_cache=args.worker_cache, shared_dir=args.shared_dir, s3_sync=args.s3_sync,
                    keep_mapped=not args.ilm_only, progress=progress)
    print(f"master listening on {master.address[0]}:{master.address[1]}", flush=True)
    if not key and not args.workers:
        print(f"worker environment EVOHDL_CLUSTER_KEY={master.authkey.hex()}", flush=True)
    result = master.run(workers=args.workers, timeout=args.timeout)
    summary = benchmark_summary(result, gates, args.unique_tiles)
    summary.update(profile=args.profile, global_size=not args.no_global_size, local_workers=args.workers,
                   ilm_only=args.ilm_only, triple_win=args.triple_win)
    if args.triple_win:
        summary["checks"]["setup"] = summary["global_wns_ns"] >= 0
        summary["unique_member_area_recovery_swaps"] = sum(r["area_recovery_swaps"] for r in result["tile_rows"])
        peak = summary["master_peak_rss_mb"] + sum(summary["worker_peak_rss_mb"].values())
        summary["peak_sum_bytes"] = int(peak * 1048576)
        summary["checks"]["peak_sum_under_1_5_gb"] = summary["peak_sum_bytes"] < 1_500_000_000
    print_soc_summary(result)
    print(json.dumps(summary, indent=2))
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return 0 if all(summary["checks"].values()) else 1


if __name__ == "__main__":
    sys.exit(main())
