"""v12: out-of-core tile store, ILM, hierarchical cut-point LEC, power-aware PPA, AVX2 parity, AI tuner, scale_100m harness (small scales)."""
import json
import os
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import pytest

from evohdl.eda import native_hier as nh

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(not nh.available(), reason="native kernel not built")


@lru_cache(maxsize=1)
def _hl():
    from evohdl.eda.liberty import load_liberty
    return nh.HierLib(load_liberty(str(ROOT / "libs" / "sky130_hd_usable.lib")))


def test_param_names_match_native_enum():
    assert len(nh.PARAM_NAMES) == nh._bind().evo_hier_nparams()
    d = nh.default_params()
    assert d["rss_limit_mb"] == 1200 and d["tile_ands"] == 500000 and d["w_power"] == 12 and d["sz_w_power"] == 1


def test_tile_pipeline_lec_ilm_store(tmp_path):
    hl = _hl()
    p = str(tmp_path / "t.evt")
    r = nh.run_tile(hl, nh.gen_mac_pipe(8, 3), {"period": 8.0}, p)
    assert r["rc"] == 0 and r["lec"] == 1                      # EQUIVALENT: golden AIG vs mapped + sized netlist
    assert r["ilm_cells"] + r["ilm_ffs"] < r["cells"] + r["ffs"] and r["ilm_reduction_pct"] > 30
    assert r["ilm_power_err"] < 1e-9                           # shell power + lumped power == full-tile power
    assert nh.verify_store(p) == 3                             # mapped netlist, ILM shell, certificate; all SHA-256 verified


def test_tile_is_deterministic(tmp_path):
    hl = _hl()
    a = nh.run_tile(hl, nh.gen_irregular(3, 4000, 64, 32), {"period": 6.0}, str(tmp_path / "a.evt"))
    b = nh.run_tile(hl, nh.gen_irregular(3, 4000, 64, 32), {"period": 6.0}, str(tmp_path / "b.evt"))
    for k in ("ands_opt", "cells", "ffs", "area_um2", "wns_ns", "dyn_uw", "leak_uw", "swaps", "ilm_cells", "id"):
        assert a[k] == b[k], k


def test_injected_fault_is_caught_by_tile_lec(tmp_path):
    r = nh.run_tile(_hl(), nh.gen_mac_pipe(6, 2), {"period": 8.0, "fault": 1}, str(tmp_path / "f.evt"))
    assert r["lec"] == 0                                        # NOT equivalent -- the prover must not rubber-stamp a broken netlist


def test_certificate_cache_dedup_mode_a(tmp_path):
    r = nh.run_hier(_hl(), {"mode": 0, "total_ands": 60000, "mac_w": 8, "rows_per_stage": 3, "period": 8.0}, str(tmp_path / "a.evt"))
    assert r["instances"] > 5 and r["unique_modules"] == 1 and r["tiles_run"] == 1     # one synthesis for all instances
    assert r["tile_lec_all"] == 1 and r["miter_verdict"] == 1 and r["miter_mismatches"] == 0
    assert r["ilm_reduction_pct"] > 30                         # aggregated ILM reduction is reported (regression: it was lost in a refactor once)
    assert r["miter_pairs"] >= r["instances"] * 32
    assert r["global_wns_ns"] >= r["global_wns_before_sizing_ns"] - 1e-9


def test_global_ilm_sta_matches_flat_sta_for_one_instance(tmp_path):
    r = nh.run_hier(_hl(), {"mode": 0, "total_ands": 1, "mac_w": 8, "rows_per_stage": 3, "period": 5.0, "global_size": 0}, str(tmp_path / "a.evt"))
    assert r["instances"] == 1
    assert r["global_wns_ns"] <= r["tile_wns_ns"] + 1e-9            # the ILM is never more optimistic than the flat STA ...
    assert r["tile_wns_ns"] - r["global_wns_ns"] < 0.05               # ... and stays within a few ps of it (rise/fall folded to the pessimistic edge)


def test_boundary_miter_catches_miswire(tmp_path):
    r = nh.run_hier(_hl(), {"mode": 0, "total_ands": 20000, "mac_w": 8, "rows_per_stage": 3, "miswire": 1}, str(tmp_path / "m.evt"))
    assert r["tile_lec_all"] == 1 and r["miter_verdict"] == 0 and r["miter_mismatches"] > 0


def test_mode_b_distinct_tiles_bypass_dedup_and_respect_memory_governor(tmp_path):
    r = nh.run_hier(_hl(), {"mode": 1, "total_ands": 12000, "tile_ands": 3000, "ni": 64, "nout": 32, "jobs": 4, "rss_limit_mb": 1200, "period": 8.0}, str(tmp_path / "b.evt"))
    assert r["tiles_run"] == r["unique_modules"] == r["instances"] >= 4 and r["cert_hits"] == 0
    assert r["tile_lec_all"] == 1 and r["miter_verdict"] == 1
    assert r["peak_rss_mb"] < 1200
    tiny = nh.run_hier(_hl(), {"mode": 1, "total_ands": 6000, "tile_ands": 3000, "ni": 64, "nout": 32, "jobs": 4, "rss_limit_mb": 1, "est_bytes_per_and": 1e9, "period": 8.0}, str(tmp_path / "c.evt"))
    assert tiny["jobs_used"] == 1                               # impossible budget -> one tile at a time, never more


def test_power_aware_flow_reduces_power_at_equal_timing(tmp_path):
    hl = _hl(); nat = nh.gen_irregular(11, 6000, 64, 32)
    base = nh.run_tile(hl, nat, {"w_power": 0, "sz_w_power": 0, "period": 8.0, "lec": 0}, str(tmp_path / "x.evt"))
    pw = nh.run_tile(hl, nat, {"w_power": 12, "sz_w_power": 3, "period": 8.0, "lec": 0}, str(tmp_path / "y.evt"))
    assert pw["dyn_uw"] + pw["leak_uw"] < base["dyn_uw"] + base["leak_uw"]
    assert pw["min_period_ns"] <= base["min_period_ns"] * 1.02 + 1e-9


def test_activity_follows_input_toggle_rate():
    nat = nh.gen_mac_pipe(6, 2)
    lo, hi = nh.activity(nat, 8, 0.05, 3, 5), nh.activity(nat, 8, 0.5, 3, 5)
    assert lo[1:].mean() < hi[1:].mean()


def test_store_records_survive_reopen_and_detect_corruption(tmp_path):
    p = tmp_path / "t.evt"
    nh.run_tile(_hl(), nh.gen_mac_pipe(6, 2), {"period": 8.0}, str(p))
    assert nh.verify_store(str(p)) == 3
    raw = bytearray(p.read_bytes()); raw[4096 + 64 + 5] ^= 0xFF; p.write_bytes(bytes(raw))
    assert nh.verify_store(str(p)) == -1


@pytest.mark.skipif(shutil.which("g++") is None or "avx2" not in open("/proc/cpuinfo").read() if os.path.exists("/proc/cpuinfo") else True, reason="needs g++ and an AVX2 CPU")
def test_avx2_build_is_bit_identical_to_scalar(tmp_path):
    # both variants are built explicitly (the default .so is AVX2=auto, i.e. AVX2 on AVX2 hosts, so it can no longer stand in for "scalar")
    sos = {}
    for tag, extra in (("scalar", ["-mno-avx2"]), ("avx2", ["-mavx2", "-mpopcnt", "-ffp-contract=off"])):
        so = tmp_path / f"{tag}.so"
        subprocess.run(["g++", "-std=c++17", "-O3", "-fPIC", "-pthread", "-shared", *extra, "-o", str(so), str(ROOT / "native" / "api.cpp")], check=True)
        sos[tag] = str(so)
    # load exactly the .so under test: native.load() silently falls back to native/evohdl_native.so (AVX2 on CI) if EVOHDL_NATIVE_LIB fails
    code = ("import os,sys,json,ctypes; sys.path.insert(0,%r)\nfrom evohdl.eda import native\n"
            "lib=ctypes.CDLL(os.environ['EVOHDL_NATIVE_LIB']); native._bind(lib); native._lib=lib; native._tried=True\n"
            "from evohdl.eda import native_hier as nh\nfrom evohdl.eda.liberty import load_liberty\n"
            "hl=nh.HierLib(load_liberty(%r)); r=nh.run_tile(hl, nh.gen_irregular(5,5000,64,32), {'period':6.0}, %r)\n"
            "print(json.dumps({k:r[k] for k in ('cells','area_um2','wns_ns','dyn_uw','leak_uw','swaps','ilm_cells','lec')}), nh.simd_enabled())" % (str(ROOT), str(ROOT / "libs" / "sky130_hd_usable.lib"), str(tmp_path / "z.evt")))
    outs = []
    for tag in ("scalar", "avx2"):
        env = dict(os.environ); env["EVOHDL_NATIVE_LIB"] = sos[tag]
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
        assert r.returncode == 0, f"{tag} run failed:\n{r.stderr[-2000:]}"
        outs.append(r.stdout.strip())
    assert outs[0].endswith("False") and outs[1].endswith("True"), f"scalar={outs[0]}\navx2={outs[1]}"
    assert outs[0][:-5] == outs[1][:-4]


def test_ai_tuner_beats_random_and_runs_on_a_tile(tmp_path):
    import math
    import numpy as np
    from evohdl import ai_tuner

    def f(k):
        return 0.1 + math.log(k["target_delay"] / 6.0) ** 2 + 0.003 * (k["w_power"] - 7) ** 2 + 0.02 * (k["max_cuts"] - 6) ** 2
    wins = 0
    for seed in range(6):
        t = ai_tuner.Tuner(seed=seed)
        for _ in range(24):
            k = t.suggest(); t.observe(k, None, f(k))
        rnd = min(f(t._decode(np.random.default_rng(seed + 50).random(len(t.names)))) for _ in range(1))
        r = np.random.default_rng(seed + 50); rnd = min(f(t._decode(r.random(len(t.names)))) for _ in range(24))
        wins += t.best()[1] <= rnd
    assert wins >= 5
    params, hist, tuner = ai_tuner.tune_tile(_hl(), nh.gen_irregular(2, 3000, 64, 32), {"period": 8.0}, trials=6, objective="edp", store_path=str(tmp_path / "tune.evt"))
    assert len(hist) == 6 and min(h["cost"] for h in hist) <= hist[0]["cost"]
    t2 = ai_tuner.Tuner(); t2.load_json(tuner.to_json()); assert t2.best()[1] == tuner.best()[1]


def test_harness_script_runs_and_fails_loudly_over_rss_limit(tmp_path):
    cmd = [sys.executable, str(ROOT / "scripts" / "scale_100m.py"), "--mode", "both", "--gates", "30000", "--tile-ands", "5000", "--mac-w", "8", "--ni", "64", "--nout", "32",
           "--period", "8", "--store-dir", str(tmp_path), "--json", str(tmp_path / "o.json")]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-800:] + r.stderr[-800:]
    assert "EQUIVALENT" in r.stdout and "Peak RSS" in r.stdout and json.loads((tmp_path / "o.json").read_text())["results"]
    r2 = subprocess.run(cmd + ["--rss-limit-mb", "10"], capture_output=True, text=True)
    assert r2.returncode == 1 and "EXCEEDS" in r2.stdout


def test_native_off_keeps_old_flows(tmp_path):
    env = dict(os.environ, EVOHDL_NATIVE="0"); env.pop("EVOHDL_NATIVE_LIB", None)
    out = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r)\nfrom evohdl.eda import native_hier as nh; print(nh.available())" % str(ROOT)], capture_output=True, text=True, env=env).stdout.strip()
    assert out == "False"
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "scale_100m.py"), "--mode", "a"], capture_output=True, text=True, env=env)
    assert r.returncode == 2 and "native" in r.stderr


# --- skip the whole module when the native kernel is disabled (EVOHDL_NATIVE=0) or cannot be built: these tests exercise the C++ kernel directly
import pytest as _pt_guard  # noqa: E402
from evohdl.eda import native as _native_guard  # noqa: E402
if _native_guard.load() is None:
    _pt_guard.skip("native kernel disabled or unavailable", allow_module_level=True)
