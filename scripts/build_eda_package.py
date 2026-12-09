#!/usr/bin/env python3
"""Build the distributable `evohdl-eda` package: ONLY the from-scratch native kernel (eda + hdl + pd), the synthetic
library, the original seed ALU, a proprietary licence (draft) and the relevant tests. Excludes PicoRV32 and every
module that wraps Yosys/Verilator/OpenLane. Runs the packaged tests before reporting success.

    python scripts/build_eda_package.py [--out dist] [--license commercial|mit]
"""
import argparse
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION = "0.1.0"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="dist")
    ap.add_argument("--license", choices=["commercial", "mit"], default="commercial")
    a = ap.parse_args()
    dst = Path(a.out) / f"evohdl-eda-{VERSION}"
    if dst.exists():
        shutil.rmtree(dst)
    (dst / "evohdl").mkdir(parents=True)
    ig = shutil.ignore_patterns("__pycache__", "*.pyc")
    for pkg in ("eda", "hdl", "pd"):
        shutil.copytree(ROOT / "evohdl" / pkg, dst / "evohdl" / pkg, ignore=ig)
    # compare.py wraps Yosys (imports evohdl.sandbox) -> not part of the standalone kernel
    cmp_ = dst / "evohdl" / "eda" / "compare.py"
    if cmp_.exists():
        cmp_.unlink()
    cli = dst / "evohdl" / "eda" / "cli.py"
    txt = cli.read_text()
    a0 = txt.index("def cmd_compare")
    a1 = txt.index("def main(")
    txt = txt[:a0] + txt[a1:]
    a2 = txt.index('    p = sub.add_parser("compare"')
    a3 = txt.index('    p = sub.add_parser("regress"')
    txt = txt[:a2] + txt[a3:]
    cli.write_text(txt)
    (dst / "evohdl" / "__init__.py").write_text('"""evohdl-eda: native logic synthesis, verification, STA and place & route."""\n')
    shutil.copy(ROOT / "evohdl" / "paths.py", dst / "evohdl" / "paths.py")
    (dst / "libs").mkdir()
    shutil.copy(ROOT / "libs" / "tiny_generic.lib", dst / "libs" / "tiny_generic.lib")
    (dst / "designs" / "seed").mkdir(parents=True)
    for f in (ROOT / "designs" / "seed").glob("*.v"):
        if "picorv32" not in f.name.lower():        # third-party RTL stays out of the commercial package
            shutil.copy(f, dst / "designs" / "seed" / f.name)
    if (ROOT / "designs" / "examples").exists():
        shutil.copytree(ROOT / "designs" / "examples", dst / "designs" / "examples", ignore=ig)
    shutil.copytree(ROOT / "benchmarks" / "rtl", dst / "benchmarks" / "rtl", ignore=ig)
    shutil.copy(ROOT / "NOTICE", dst / "NOTICE")
    shutil.copy(ROOT / "docs" / "PD_KERNEL.md", dst / "PD_KERNEL.md")
    shutil.copy(ROOT / "scripts" / "fetch_sky130_lib.sh", dst / "fetch_sky130_lib.sh")
    (dst / "config").mkdir()
    shutil.copy(ROOT / "config" / "tech_sky130.json", dst / "config" / "tech_sky130.json")
    (dst / "tests").mkdir()
    for t in ("test_pd_native.py", "test_prime_alu32_golden.py", "test_mapper_v2.py", "test_techmap_real_lib_names.py",
              "test_cec_sweep.py", "test_choices.py", "test_determinism.py"):
        shutil.copy(ROOT / "tests" / "unit" / t, dst / "tests" / t)
    for t in sorted((ROOT / "tests" / "unit").glob("test_eda*.py")) + sorted((ROOT / "tests" / "unit").glob("test_native*.py")):
        shutil.copy(t, dst / "tests" / t.name)
    if a.license == "commercial":
        body = (ROOT / "LICENSE-COMMERCIAL.draft.md").read_text()
        lic = '{ file = "LICENSE" }'
    else:
        body = (ROOT / "LICENSE").read_text()
        lic = '{ text = "MIT" }'
    (dst / "LICENSE").write_text(body)
    (dst / "README.md").write_text(
        "# evohdl-eda\n\nNative (no external tools) logic synthesis, equivalence checking, STA/power and place & route.\n\n"
        "```\npython -m evohdl.eda flow designs/seed/prime_alu32.v --top prime_alu32\n"
        "python -m evohdl.pd designs/seed/prime_alu32.v --top prime_alu32 --out-dir pnr_out\n```\n\n"
        "See PD_KERNEL.md for scope and limits (global routing only, generic tech unless --tech is supplied).\n")
    (dst / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["setuptools>=68"]\nbuild-backend = "setuptools.build_meta"\n\n'
        f'[project]\nname = "evohdl-eda"\nversion = "{VERSION}"\nrequires-python = ">=3.10"\n'
        f'license = {lic}\ndependencies = ["numpy>=1.24"]\n\n[project.optional-dependencies]\ndev = ["pytest>=7.4"]\n\n'
        '[tool.setuptools.packages.find]\ninclude = ["evohdl*"]\n\n'
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\npythonpath = ["."]\n')
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=dst, capture_output=True, text=True)
    print(r.stdout[-600:])
    if r.returncode != 0:
        print(r.stderr[-800:])
        return r.returncode
    for p in dst.rglob("__pycache__"):
        shutil.rmtree(p, ignore_errors=True)
    zp = Path(a.out) / f"evohdl-eda-{VERSION}.zip"
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(dst.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(dst.parent))
    print("built", zp)
    return 0


if __name__ == "__main__":
    sys.exit(main())
