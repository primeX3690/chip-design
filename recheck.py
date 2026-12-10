# Runs parallel post-route CEC on OpenLane SKY130 builds and updates VERIFIED_BENCHMARKS.md.
import json, multiprocessing as mp, os, sys, time
from pathlib import Path
sys.path.insert(0, ".")
from ppa import run_sky130_ppa as R, tile_export as T
from scripts.make_verified import main as make_verified

LIMIT = float(os.environ.get("CEC_LIMIT_S", "1200"))      # seconds per check
out = Path(os.environ.get("RESULTS", "benchmarks/sky130_ppa_results.json"))
data = json.loads(out.read_text())
gold = {"rl_tile": T.proxy_tile()[1],
        "picorv32_alu": T.from_rtl(Path("designs/seed/picorv32_alu.v").read_text(), "picorv32_alu")[1]}


def job(q, d, v):
    q.put(R.post_route_cec(Path("build/sky130_ppa", d, v).resolve(), d, gold[d]))


ctx, jobs = mp.get_context("fork"), []
for r in data["rows"]:
    if r["status"] in ("OK", "FLOW_ERROR") and r.get("cell_area_um2") is not None:
        q = ctx.Queue()
        p = ctx.Process(target=job, args=(q, r["design"], r["variant"]))
        p.start()
        jobs.append((r, p, q))
t0 = time.time()
for r, p, q in jobs:                                      # all checks run in parallel
    p.join(max(1.0, LIMIT - (time.time() - t0)))
    if p.is_alive():
        p.terminate()
        res = ("UNKNOWN", f"CEC did not finish within {LIMIT:.0f} s")
    else:
        res = q.get() if not q.empty() else ("UNKNOWN", "CEC process crashed")
    r["post_route_cec"], r["cec_detail"] = res
    print(f"{r['design']:14s} {r['variant']:13s} {r['status']:10s} CEC={res[0]}  {res[1]}", flush=True)
out.write_text(json.dumps(data, indent=1) + "\n")
if "RESULTS" not in os.environ:
    out.with_suffix(".md").write_text(R.markdown(data["rows"]))
    make_verified()
    print(out.with_suffix(".md").read_text())
