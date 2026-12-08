import argparse
import json
import sys

from evohdl.paths import REPO_ROOT
from evohdl.pd.flow import run_pnr
from evohdl.pd.tech import Tech


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m evohdl.pd", description="Native place & route (no external tools).")
    ap.add_argument("rtl")
    ap.add_argument("--top")
    ap.add_argument("--lib", default=str(REPO_ROOT / "libs" / "tiny_generic.lib"))
    ap.add_argument("--tech", help="JSON overriding evohdl.pd.tech.Tech fields")
    ap.add_argument("--period", type=float, default=2.0)
    ap.add_argument("--sdc")
    ap.add_argument("--effort", type=int, default=2)
    ap.add_argument("--objective", choices=["area", "delay"], default="area")
    ap.add_argument("--out-dir", default="pnr_out")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--dont-use", action="append", help="fnmatch cell pattern to exclude (repeatable); sky130 gets a sane default")
    a = ap.parse_args(argv)
    rep = run_pnr(a.rtl, a.top, a.lib, a.out_dir, Tech.load(a.tech), a.period, a.effort, a.objective, a.sdc, a.seed, dont_use=a.dont_use)
    print(json.dumps({k: rep[k] for k in ("placement", "routing", "timing", "checks")}, indent=2))
    return 0 if rep["checks"]["clean"] and rep["synthesis"]["verified"] != "NOT_EQUIVALENT" else 1


if __name__ == "__main__":
    sys.exit(main())
