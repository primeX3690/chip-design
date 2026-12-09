import json
import random
from pathlib import Path

import pytest

from benchmarks import run_real_benchmarks as R
from evohdl.eda.elaborate import elaborate

ROOT = Path(__file__).resolve().parent.parent


def test_epfl_and_riscv_run_and_are_equivalence_checked(tmp_path):
    out = tmp_path / "r.json"
    rc = R.main(["--only", "ctrl,picorv32_alu", "--effort", "1", "--out", str(out), "--netlists", str(tmp_path / "n")])
    rows = {r["name"]: r for r in json.loads(out.read_text())["rows"]}
    assert rc == 0 and {r["status"] for r in rows.values()} == {"CEC_PASS"}
    assert (tmp_path / "n" / "ctrl.v").exists()


def test_signed_ops_match_golden_model():
    g = elaborate((ROOT / "designs" / "seed" / "picorv32_alu.v").read_text(), "picorv32_alu")
    m = (1 << 32) - 1

    def s(v):
        return v - (1 << 32) if v >> 31 else v
    rnd = random.Random(5)
    for n in range(600):
        a, b = (rnd.choice([0, 1, 31, m, 1 << 31, m >> 1]) if rnd.random() < .3 else rnd.getrandbits(32) for _ in range(2))
        op, sh = n % 10, b & 31
        exp = [a + b, a - b, a << sh, int(s(a) < s(b)), int(a < b), a ^ b, a >> sh, s(a) >> sh, a | b, a & b][op] & m
        inp = {f"{k}[{i}]": (v >> i) & 1 for k, v, w in (("reg_op1", a, 32), ("reg_op2", b, 32), ("alu_op", op, 4)) for i in range(w)}
        got = g.simulate(inp)[0]
        assert sum(got[f"alu_out[{i}]"] << i for i in range(32)) == exp, (a, b, op)


def test_signed_shift_inside_unsigned_expression_stays_unsupported():
    src = "module t(input [3:0] a, input c, output [3:0] y);\n assign y = c ? ($signed(a) >>> 1) : a;\nendmodule\n"
    with pytest.raises(Exception, match="signed shift"):
        elaborate(src, "t")
