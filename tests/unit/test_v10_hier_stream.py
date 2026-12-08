"""v10 phase 3: Yosys-JSON hierarchy (offline fixture) + 10M-gate streaming flow + C++ bridge."""
import copy
import json
import random
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(Path(__file__).resolve().parent))
from yhier_fixture import make_design
from evohdl.eda import native
from evohdl.eda.liberty import load_liberty
from evohdl import yosys_hier as yh

pytestmark = pytest.mark.skipif(not native.available(), reason="C++ kernel not built")
LIB = load_liberty(str(ROOT / "libs" / "sky130_hd_usable.lib"))


def _pat(vals, j):
    return sum(((v >> j) & 1) << k for k, v in enumerate(vals))


def test_fixture_file_matches_generator_and_loads():
    on_disk = json.loads((ROOT / "tests" / "fixtures" / "hier_adders.json").read_text())
    d = yh.load_yosys_json(str(ROOT / "tests" / "fixtures" / "hier_adders.json"))
    assert on_disk == json.loads(json.dumps(make_design()))
    assert d.order.index("fa") < d.order.index("add4") < d.order.index("alu") < d.order.index("top")
    assert yh.dependency_dag(d)["top"] == ["add4", "alu"]


def test_cycle_and_unsupported_cells_are_rejected_clearly():
    des = make_design()
    des["modules"]["fa"]["cells"]["loop"] = {"type": "top", "parameters": {}, "attributes": {}, "connections": {}}
    with pytest.raises(ValueError, match="cycle"):
        yh.load_yosys_json(des)
    des = make_design()
    des["modules"]["fa"]["cells"]["ff"] = {"type": "$dff", "parameters": {"WIDTH": "1", "CLK_POLARITY": "1"}, "attributes": {},
                                           "connections": {"CLK": [2], "D": [2], "Q": [90]}, "port_directions": {"CLK": "input", "D": "input", "Q": "output"}}
    with pytest.raises(yh.Unsupported, match=r"\$dff"):
        yh.synthesize_hierarchy(yh.load_yosys_json(des), LIB, "fa")


def test_signatures_are_structural_and_library_normalised():
    d1 = yh.load_yosys_json(make_design()); s1 = yh.compute_signatures(d1, LIB)
    des = make_design()
    des["modules"]["fa2"] = copy.deepcopy(des["modules"]["fa"])                      # same logic under another name
    d2 = yh.load_yosys_json(des); s2 = yh.compute_signatures(d2, LIB)
    assert s2["fa2"] == s2["fa"] == s1["fa"] and s1["add4"] == s2["add4"]
    assert yh.compute_signatures(yh.load_yosys_json(make_design()), None)["fa"] != s1["fa"]       # library hash is part of the key


def test_word_level_cells_match_python_integer_semantics():
    d = yh.load_yosys_json(make_design())
    r = yh.synthesize_hierarchy(d, LIB, "wl")
    assert r["certificate"]["cutpoint_lec"] == "EQUIVALENT"
    rnd = random.Random(11); NB = 64
    P = [rnd.getrandbits(8) for _ in range(NB)]; Q = [rnd.getrandbits(8) for _ in range(NB)]; SH = [rnd.getrandbits(3) for _ in range(NB)]
    ins = {}
    for j in range(8):
        ins[f"p[{j}]"] = _pat(P, j); ins[f"q[{j}]"] = _pat(Q, j)
    for j in range(3):
        ins[f"sh[{j}]"] = _pat(SH, j)
    o = r["flat_aig"].simulate(ins, {}, NB)[0]
    val = lambda nm, w, k: sum(((o[f"{nm}[{i}]" if w > 1 else nm] >> k) & 1) << i for i in range(w))
    for k in range(NB):
        p, q, s = P[k], Q[k], SH[k]
        assert val("add", 8, k) == (p + q) % 256 and val("sub", 8, k) == (p - q) % 256 and val("mul", 8, k) == (p * q) % 256
        assert val("lt", 1, k) == int(p < q) and val("ge", 1, k) == int(p >= q) and val("xr", 1, k) == bin(p).count("1") % 2
        assert val("shl", 8, k) == (p << s) % 256


def test_hierarchy_synthesis_dedup_formal_certificate_and_ilm():
    d = yh.load_yosys_json(make_design(n_add=4, n_alu=2))
    r = yh.synthesize_hierarchy(d, LIB, "top", jobs=1)
    c = r["certificate"]
    assert c["cutpoint_lec"] == "EQUIVALENT" and c["block_lec"] == "EQUIVALENT"          # formal, no simulation
    dd = r["dedup"]
    assert dd["module_instances"] == 33 and dd["stamped_leaf_blocks"] == 24                # 6 add4 x 4 fa
    assert dd["unique_blocks"] < dd["partition_blocks"]                                    # repeated instances synthesised once
    assert all(b["ilm"]["cells"] > 0 and b["ilm"]["output_arrival_ns"] for b in c["blocks"])
    json.dumps(c)                                                                          # certificate is serialisable
    # function of the flat AIG == pure-Python reference of the fixture (add4 ripple adders and the alu)
    rnd = random.Random(2); NB = 64
    vals = {}
    ins = {}
    for k in range(4):
        vals[f"a{k}"] = [rnd.getrandbits(4) for _ in range(NB)]; vals[f"b{k}"] = [rnd.getrandbits(4) for _ in range(NB)]; vals[f"c{k}"] = [rnd.getrandbits(1) for _ in range(NB)]
    for k in range(2):
        vals[f"x{k}"] = [rnd.getrandbits(4) for _ in range(NB)]; vals[f"y{k}"] = [rnd.getrandbits(4) for _ in range(NB)]; vals[f"op{k}"] = [rnd.getrandbits(1) for _ in range(NB)]
    for nm, v in vals.items():
        w = 1 if nm[0] == "c" or nm.startswith("op") else 4
        for j in range(w):
            ins[nm if w == 1 else f"{nm}[{j}]"] = _pat(v, j)
    o = r["flat_aig"].simulate(ins, {}, NB)[0]
    get = lambda nm, w, k: sum(((o[nm if w == 1 else f"{nm}[{i}]"] >> k) & 1) << i for i in range(w))
    for k in range(NB):
        for m in range(4):
            tot = vals[f"a{m}"][k] + vals[f"b{m}"][k] + vals[f"c{m}"][k]
            assert get(f"s{m}", 4, k) == tot % 16 and get(f"o{m}", 1, k) == tot // 16
        for m in range(2):
            x, y, op = vals[f"x{m}"][k], vals[f"y{m}"][k], vals[f"op{m}"][k]
            andw = x & y; exp = andw if op else (((x + andw) % 16) ^ y)
            assert get(f"r{m}", 4, k) == exp and get(f"eq{m}", 1, k) == int(x == y)


def test_hierarchy_result_is_jobs_independent():
    d = yh.load_yosys_json(make_design())
    sig = lambda j: sorted((c.type, tuple(sorted(c.pins.items()))) for c in yh.synthesize_hierarchy(d, LIB, "top", jobs=j)["netlist"].cells)
    assert sig(1) == sig(2)


def test_csa_blocks_are_a_correct_multiplier_and_dedup_by_signature():
    from evohdl.eda import streaming as st
    n, rnd, NB = 10, random.Random(1), 64
    A = [rnd.getrandbits(n) for _ in range(NB)]; B = [rnd.getrandbits(n) for _ in range(NB)]
    nets = {f"a[{j}]": _pat(A, j) for j in range(n)}; nets.update({f"b[{j}]": _pat(B, j) for j in range(n)})
    prod, prev = {}, {}
    for (r0, r1, kind) in st.csa_plan(n, 3):
        nat, ins, outs = st.csa_block(n, r0, r1, kind)
        res = native.from_native(nat).simulate({nm: (prev[nm] if nm.startswith(("si", "ci")) else nets[nm]) for nm in ins}, {}, NB)[0]
        prev = {}
        for nm, v in res.items():
            if nm.startswith("so"): prev["si" + nm[2:]] = v
            elif nm.startswith("co"): prev["ci" + nm[2:]] = v
            else: prod[nm] = v
    for k in range(NB):
        assert sum(((prod[f"p[{i}]"] >> k) & 1) << i for i in range(2 * n)) == A[k] * B[k]
    sigs = {st.signature(st.csa_block(64, *b)[0]) for b in st.csa_plan(64, 8)}
    assert len(sigs) == 3                                         # first rows, identical middle blocks, final adder


@pytest.mark.parametrize("design", ["multiplier", "soc"])
def test_streaming_flow_blocks_proven_and_end_to_end_simulation(design, tmp_path):
    from evohdl.eda import streaming as st
    r = st.run_streaming(design, 80000, LIB, block_ands=15000, vectors=32, out_path=str(tmp_path / "o.v"))
    assert r["block_lec"] == "EQUIVALENT" and r["end_to_end_sim"] == "PASS"
    assert r["net_audit"]["multi_driven"] == 0 and r["net_audit"]["undriven_read"] == 0
    assert r["unique_modules"] < r["instances"] and r["peak_rss_mb"] > 0
    v = (tmp_path / "o.v").read_text()
    assert v.count("module evo_top") == 1 and v.count("endmodule") == r["unique_modules"] + 1


def test_scale_10m_script_small_run_prints_required_metrics():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "scale_10m.py"), "--gates", "150000", "--block-ands", "20000", "--vectors", "16"],
                       capture_output=True, text=True, cwd=str(ROOT))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PEAK_RSS_MB=" in r.stdout and "RUNTIME_S=" in r.stdout and "CUTPOINT_LEC=BLOCK_PROOFS_EQUIVALENT" in r.stdout


# --- skip the whole module when the native kernel is disabled (EVOHDL_NATIVE=0) or cannot be built: these tests exercise the C++ kernel directly
import pytest as _pt_guard  # noqa: E402
from evohdl.eda import native as _native_guard  # noqa: E402
if _native_guard.load() is None:
    _pt_guard.skip("native kernel disabled or unavailable", allow_module_level=True)
