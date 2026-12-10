#!/usr/bin/env python3
"""Verify the routed netlists associated with Sky130 PPA results in parallel."""
from __future__ import annotations

import argparse
import json
import math
import multiprocessing as mp
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ppa import run_sky130_ppa as ppa  # noqa: E402
from ppa import tile_export  # noqa: E402

DEFAULT_RESULTS = ROOT / "benchmarks" / "sky130_ppa_results.json"


def verify_row(results, row, work: Path, timeout: float) -> None:
    with results:
        try:
            design = row["design"]
            if design == "rl_tile":
                _, golden = tile_export.proxy_tile()
            elif design == "picorv32_alu":
                source = ROOT / "designs" / "seed" / "picorv32_alu.v"
                _, golden = tile_export.from_rtl(source.read_text(), design)
            else:
                raise ValueError(f"no golden logic for {design}")
            verdict = ppa.post_route_cec(work / design / row["variant"], design, golden,
                                         run_tag=row["run_tag"], netlist_sha256=row["netlist_sha256"],
                                         timeout=max(1, timeout - 10))
        except Exception as exc:
            verdict = "UNKNOWN", f"{type(exc).__name__}: {exc}"[:300]
        results.send(verdict)


def verify_rows(rows: list[dict], work: Path, timeout: float) -> None:
    context = mp.get_context("fork")
    jobs = []
    try:
        for row in rows:
            if row["status"] not in {"OK", "FLOW_ERROR"}:
                continue
            if not row.get("run_tag") or not row.get("netlist_sha256"):
                row.update(post_route_cec="UNKNOWN", cec_detail="missing measured netlist identity")
                continue
            receiver, sender = context.Pipe(duplex=False)
            worker = context.Process(target=verify_row, args=(sender, row, work, timeout))
            worker.start()
            sender.close()
            jobs.append((worker, receiver, row, time.monotonic() + timeout))
        for worker, receiver, row, deadline in jobs:
            worker.join(max(0, deadline - time.monotonic()))
            if worker.is_alive():
                verdict = "UNKNOWN", f"CEC timed out after {timeout:g} s"
            elif worker.exitcode:
                verdict = "UNKNOWN", f"CEC worker exited with code {worker.exitcode}"
            else:
                try:
                    verdict = receiver.recv()
                except EOFError:
                    verdict = "UNKNOWN", "CEC worker returned no verdict"
            row["post_route_cec"], row["cec_detail"] = verdict
            print(f"{row['design']}/{row['variant']}: {verdict[0]} ({verdict[1]})", flush=True)
    finally:
        for worker, receiver, _, _ in jobs:
            if worker.is_alive():
                worker.kill()
            worker.join()
            worker.close()
            receiver.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=DEFAULT_RESULTS)
    parser.add_argument("--work", type=Path, default=ROOT / "build" / "sky130_ppa")
    parser.add_argument("--timeout", type=float, default=1200, help="seconds per CEC worker")
    args = parser.parse_args(argv)
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be a positive finite number")
    data = json.loads(args.results.read_text())
    if data.get("dry_run") or not data["rows"]:
        parser.error("the results file must contain measured Sky130 rows")
    verify_rows(data["rows"], args.work.resolve(), args.timeout)
    args.results.write_text(json.dumps(data, indent=1) + "\n")
    args.results.with_suffix(".md").write_text(ppa.markdown(data["rows"]))
    if args.results.resolve() == DEFAULT_RESULTS:
        ppa.make_verified()
    return 0 if all(row["status"] == "OK" and row["post_route_cec"] == "PASS" and ppa.complete_ppa(row)
                    for row in data["rows"]) else 1


if __name__ == "__main__":
    sys.exit(main())
