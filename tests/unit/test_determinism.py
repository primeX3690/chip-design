"""The flow must be reproducible: same input -> same netlist regardless of PYTHONHASHSEED."""
import os
import subprocess
import sys

from evohdl.paths import REPO_ROOT

SCRIPT = r"""
import sys
sys.path.insert(0, %r)
from evohdl.eda.elaborate import elaborate
from evohdl.eda.flow import run_flow
from evohdl.eda.liberty import load_liberty
lib = load_liberty(%r)
src = open(%r).read()
r = run_flow(elaborate(src, 'alu_basic'), lib, 'alu_basic', 2, 'area', 5.0)
print(r['area'], r['cells'], r['ands_after'])
"""


def test_flow_result_is_independent_of_hash_seed():
    code = SCRIPT % (str(REPO_ROOT), str(REPO_ROOT / "libs" / "tiny_generic.lib"), str(REPO_ROOT / "designs/seed/alu_basic.v"))
    outs = set()
    for seed in ("1", "2", "3"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=300)
        assert r.returncode == 0, r.stderr[-400:]
        outs.add(r.stdout.strip())
    assert len(outs) == 1, outs


def test_variants_hash_seed_independent():
    """Sequential elaboration + flow must not depend on PYTHONHASHSEED (regression: unsorted register-name set)."""
    import subprocess, sys, os
    code = ("import sys;sys.path.insert(0,'.');from pathlib import Path;"
            "import evohdl.eda.elaborate as E;"
            "vs=E.elaborate_variants(Path('designs/seed/mult_seq8.v').read_text(),'mult_seq8');"
            "print([hash((tuple(v.f0),tuple(v.f1))) for v in vs])")
    outs = {subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                           env={**os.environ, "PYTHONHASHSEED": s}).stdout for s in ("0", "1", "2")}
    assert len(outs) == 1
