"""v13: RL PPA agent, cloud pay-as-you-go service (ledger, metering, receipts, API, dashboard) and the distributed master/worker cluster."""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from functools import lru_cache
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from evohdl.eda import native_hier as nh  # noqa: E402

NATIVE = nh.available()
needs_native = pytest.mark.skipif(not NATIVE, reason="native kernel not built")
V_XOR = "module m(input a, input b, output y); assign y = a ^ b; endmodule"
V_ADD = "module add4(input [3:0] a, input [3:0] b, output [4:0] y); assign y = a + b; endmodule"


@lru_cache(maxsize=1)
def _hl():
    from evohdl.eda.liberty import load_liberty
    return nh.HierLib(load_liberty(str(ROOT / "libs" / "sky130_hd_usable.lib")))


# ------------------------------------------------------------------------------------------------------------------ RL agent
@needs_native
def test_rl_agent_improves_edap_over_default_single_pass_and_never_regresses(tmp_path):
    from evohdl.rl_ppa_agent import PPAEnv, RLAgent
    nat = nh.gen_irregular(4, 5000, 64, 32)
    env = PPAEnv(_hl(), nat, {"period": 8.0}, objective="edap", horizon=5, store_path=str(tmp_path / "rl.evt"))
    agent = RLAgent(seed=4)
    r = agent.train(env, episodes=3)
    assert r["best"]["J"] <= r["default"]["J"]                           # the default pass is always a candidate
    assert r["improvement_pct"] >= 3.0, r                                # and the agent finds a measurably better EDAP on this tile
    assert r["passes"] > 10 and r["states_visited"] >= 1
    # the winning knobs reproduce when re-applied through the native flow
    p = agent.params_for({"period": 8.0}, env.base["period_ns"])
    res = nh.run_tile(_hl(), nat, {**p, "lec": 0, "global_size": 0}, str(tmp_path / "again.evt"))
    from evohdl.rl_ppa_agent import objective_value
    j = objective_value({"power_mw": (res["dyn_uw"] + res["leak_uw"]) * 1e-3, "period_ns": res["min_period_ns"] + p["unc"], "area_um2": res["area_um2"]}, "edap")
    assert j <= env.base["J"]
    # persistence: the Q-table survives a JSON round trip
    a2 = RLAgent(); a2.load_json(agent.to_json())
    assert set(a2.Q) == set(agent.Q) and a2.best["J"] == agent.best["J"]


def test_rl_objectives_and_actions_are_consistent():
    from evohdl.rl_ppa_agent import ACTIONS, KNOBS, objective_value
    m = {"power_mw": 2.0, "period_ns": 3.0, "area_um2": 1000.0}
    assert objective_value(m, "pdp") == pytest.approx(6.0) and objective_value(m, "edp") == pytest.approx(18.0) and objective_value(m, "edap") == pytest.approx(18.0)
    assert len(ACTIONS) == 1 + 2 * len(KNOBS)


# ------------------------------------------------------------------------------------------------------------------ cloud
def _manager(tmp_path, **kw):
    from cloud.service import JobManager, Ledger
    L = Ledger(str(tmp_path / "ledger.db"))
    return L, JobManager(str(tmp_path / "jobs"), L, max_parallel=1, **kw)


def _wait(M, acc, jid, secs=240):
    t = time.time()
    while time.time() - t < secs:
        s = M.status(acc, jid)
        if s["status"] in ("done", "failed"):
            return s
        time.sleep(0.3)
    raise TimeoutError(jid)


def test_ledger_hold_settle_and_quota(tmp_path):
    from cloud.service import AuthError, Ledger, QuotaError
    L = Ledger(str(tmp_path / "l.db")); acc, tok = L.create_account("a", 1_000_000)
    assert L.auth(tok) == acc and L.balance(acc) == 1_000_000
    with pytest.raises(AuthError):
        L.auth("nope")
    L.hold(acc, "j1", 400_000); assert L.balance(acc) == 600_000
    with pytest.raises(QuotaError):
        L.hold(acc, "j2", 700_000)
    assert L.settle(acc, "j1", 400_000, 150_000) == (150_000, 0) and L.balance(acc) == 850_000
    L.hold(acc, "j3", 100_000); charged, unbilled = L.settle(acc, "j3", 100_000, 2_000_000)        # cost above the balance: charge what exists, report the rest
    assert charged == 850_000 and unbilled == 1_150_000 and L.balance(acc) == 0
    kinds = [e["kind"] for e in L.entries(acc)]; assert {"topup", "hold", "release", "charge"} <= set(kinds)


def test_rtl_job_is_metered_receipted_and_formally_checked(tmp_path):
    from evohdl.eda.liberty import load_liberty
    from evohdl.eda.netlist_read import read_verilog_netlist
    L, M = _manager(tmp_path); acc, _ = L.create_account("t", 5_000_000)
    jid = M.submit(acc, {"type": "rtl", "target": "Balanced", "verilog": V_ADD, "top": "add4", "period": 4.0})
    s = _wait(M, acc, jid); assert s["status"] == "done", s
    d = tmp_path / "jobs" / jid
    for n in ("output_evohdl.v", "ppa_report.json", "lec_certificate.json", "receipt.json", "receipt.txt"):
        assert (d / n).exists(), n
    lib = load_liberty(str(ROOT / "libs" / "sky130_hd_usable.lib"))
    assert read_verilog_netlist((d / "output_evohdl.v").read_text(), lib, top="add4")           # the delivered Verilog parses back as a mapped netlist
    cert = json.loads((d / "lec_certificate.json").read_text()); assert cert["verdict"] == "EQUIVALENT"
    rec = json.loads((d / "receipt.json").read_text())
    assert rec["metered"]["cpu_seconds"] > 0.5 and rec["metered"]["peak_ram_mb"] > 20 and rec["metered"]["gates_processed"] > 10
    assert sum(li["amount_uc"] for li in rec["line_items"]) == rec["total_uc"] == rec["charged_uc"]
    assert L.balance(acc) == 5_000_000 - rec["charged_uc"] == rec["balance_after_uc"]              # ledger deducted exactly the receipt total (hold fully settled)
    import hashlib
    for n, h in rec["artifacts_sha256"].items():
        assert hashlib.sha256((d / n).read_bytes()).hexdigest() == h
    assert M.verify_receipt(rec); rec["total_uc"] += 1; assert not M.verify_receipt(rec)           # tampering is detected


def test_failed_job_costs_nothing(tmp_path):
    L, M = _manager(tmp_path); acc, _ = L.create_account("t", 3_000_000)
    jid = M.submit(acc, {"type": "rtl", "target": "Area", "verilog": "module broken(", "top": "broken"})
    s = _wait(M, acc, jid); assert s["status"] == "failed" and s["error"]
    assert L.balance(acc) == 3_000_000


def test_http_api_auth_quota_admin_and_dashboard(tmp_path):
    from cloud.api_server import build_api, serve_stdlib
    api = build_api(str(tmp_path), "adm", max_parallel=1); srv = serve_stdlib(api, "127.0.0.1", 0); base = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(method, path, body=None, tok=None, admin=None):
        req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(), method=method)
        if tok: req.add_header("Authorization", "Bearer " + tok)
        if admin: req.add_header("X-Admin-Token", admin)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
    try:
        s, page = call("GET", "/"); assert s == 200 and b"RL-Auto" in page and b"Low-Power" in page and b"Hierarchical bench" in page
        assert call("GET", "/healthz")[0] == 200 and call("GET", "/api/pricing")[0] == 200
        assert call("GET", "/api/account")[0] == 401 and call("POST", "/api/admin/accounts", {"name": "x"})[0] == 403
        s, b = call("POST", "/api/admin/accounts", {"name": "x", "credits": 0.05}, admin="adm"); assert s == 201; tok = json.loads(b)["token"]
        assert call("POST", "/api/jobs", {"type": "bench", "gates": 1e9, "workers": 8}, tok=tok)[0] == 402            # cannot afford the hold -> refused up front
        assert call("POST", "/api/jobs", {"type": "nonsense"}, tok=tok)[0] == 400
        assert call("POST", "/api/admin/topup", {"account": json.loads(b)["account"], "credits": 2}, admin="adm")[0] == 200
        s, b = call("POST", "/api/jobs", {"type": "rtl", "target": "Area", "verilog": V_XOR, "top": "m", "period": 3}, tok=tok); assert s == 202; jid = json.loads(b)["job"]
        t = time.time()
        while time.time() - t < 120:
            j = json.loads(call("GET", "/api/jobs/" + jid, tok=tok)[1])
            if j["status"] in ("done", "failed"): break
            time.sleep(0.3)
        assert j["status"] == "done" and "receipt.txt" in j["artifacts"] and j["cost_uc"] > 0
        other = json.loads(call("POST", "/api/admin/accounts", {"name": "y", "credits": 1}, admin="adm")[1])["token"]
        assert call("GET", "/api/jobs/" + jid, tok=other)[0] == 404                                                   # accounts cannot see each other's jobs
        assert call("GET", f"/api/jobs/{jid}/artifacts/output_evohdl.v", tok=tok)[0] == 200
        assert call("GET", f"/api/jobs/{jid}/artifacts/..%2F..%2Fledger.db", tok=tok)[0] in (404, 400)
        acct = json.loads(call("GET", "/api/account", tok=tok)[1]); assert any(e["kind"] == "charge" for e in acct["ledger"])
    finally:
        srv.shutdown()


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_dashboard_script_runs_end_to_end_against_the_server(tmp_path):
    from cloud.api_server import build_api, serve_stdlib
    from cloud.service import UC
    api = build_api(str(tmp_path), "adm", max_parallel=1); srv = serve_stdlib(api, "127.0.0.1", 0)
    try:
        _, tok = api.ledger.create_account("ui", 5 * UC)
        r = subprocess.run(["node", str(ROOT / "tests" / "fixtures" / "dashboard_smoke.js"), str(ROOT / "cloud" / "static" / "index.html"), f"http://127.0.0.1:{srv.server_address[1]}", tok, "Area"],
                           capture_output=True, text=True, timeout=200)
        assert r.returncode == 0, r.stdout[-500:] + r.stderr[-500:]
        out = json.loads(r.stdout.strip().splitlines()[-1]); assert out["kpis"] >= 6 and out["chart_nodes"] >= 4 and out["artifacts"] == 5 and not out["errors"]
    finally:
        srv.shutdown()


@needs_native
def test_bench_job_runs_on_the_cluster_with_live_progress_and_rl_auto(tmp_path):
    L, M = _manager(tmp_path); acc, _ = L.create_account("t", 20_000_000)
    jid = M.submit(acc, {"type": "bench", "target": "RL-Auto", "gates": 300000, "workers": 2, "tile_ands": 8000, "period": 8.0, "name": "soc"})
    phases = set(); t = time.time(); s = {}
    while time.time() - t < 250:
        s = M.status(acc, jid); phases.add(s["progress"].get("phase"))
        if s["status"] in ("done", "failed"): break
        time.sleep(0.2)
    assert s["status"] == "done", s
    assert {"rl-tuning", "tiles"} <= phases or "tiles" in phases
    rep = json.loads((tmp_path / "jobs" / jid / "ppa_report.json").read_text()); assert rep["rl"]["improvement_pct"] >= 0 and rep["summary"]["equivalence"] == "EQUIVALENT"
    rec = json.loads((tmp_path / "jobs" / jid / "receipt.json").read_text()); assert rec["metered"]["gates_processed"] > 2.5e5 and rec["lec_status"] == "EQUIVALENT"


def test_native_off_keeps_rtl_jobs_working_and_fails_bench_clearly(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOHDL_NATIVE", "0")
    L, M = _manager(tmp_path); acc, _ = L.create_account("t", 20_000_000)
    jid = M.submit(acc, {"type": "rtl", "target": "Area", "verilog": V_XOR, "top": "m", "period": 3}); s = _wait(M, acc, jid)
    assert s["status"] == "done" and s["summary"]["equivalence"] == "EQUIVALENT"
    jid = M.submit(acc, {"type": "bench", "target": "Balanced", "gates": 100000, "workers": 1}); s = _wait(M, acc, jid)
    assert s["status"] == "failed" and "native" in s["error"].lower()


def test_fastapi_adapter_and_dockerfile_are_present(tmp_path):
    df = (ROOT / "cloud" / "Dockerfile").read_text(); assert "HEALTHCHECK" in df and "api_server.py" in df and "AVX2=0" in df
    try:
        import fastapi  # noqa: F401
    except ImportError:
        pytest.skip("fastapi not installed (the stdlib server exercises the same routes)")
    from cloud.api_server import build_api, create_fastapi_app
    assert create_fastapi_app(build_api(str(tmp_path), "adm"))


# ------------------------------------------------------------------------------------------------------------------ distributed
MINI = {"name": "mini", "partitions": [
    {"name": "mac8", "kind": "mac", "w": 8, "rows_per_stage": 3, "target_ands": 400000},
    {"name": "mac10", "kind": "mac", "w": 10, "rows_per_stage": 3, "target_ands": 400000},
    {"name": "ctrl", "kind": "irregular", "ands": 4000, "seed": 5, "ni": 64, "nout": 32, "count": 20}]}


@needs_native
def test_cluster_synthesises_and_verifies_a_multi_partition_design(tmp_path):
    from distributed.master import run_cluster
    r = run_cluster(MINI, str(tmp_path / "m.evt"), workers=3, params={"period": 8.0})
    assert r["lec"]["status"] == "EQUIVALENT" and r["lec"]["boundary_miter"]["verdict"] == 1
    assert r["totals"]["and_nodes"] > 8e5 and r["global"]["instances"] == sum(p["instances"] for p in r["partitions"])
    assert len(r["lec"]["tile_certificates"]) == 3 and all(c["verdict"] == "EQUIVALENT" for c in r["lec"]["tile_certificates"])
    assert len({p["module_id"] for p in r["partitions"]}) == 3 and set(r["cluster"]["dag"]) == {"finish"}
    assert r["cluster"]["master_peak_rss_mb"] < 1200 and all(v < 1200 for v in r["cluster"]["worker_peak_rss_mb"].values())
    assert r["cluster"]["mb_received"] > 0.01                                                      # records really travelled over the wire into the master's store
    assert nh.verify_store(str(tmp_path / "m.evt")) >= 7                                           # 3 x (mapped + ILM + certificate) + stitched top, all SHA-256 verified


@needs_native
def test_cluster_requeues_work_of_a_crashed_worker(tmp_path):
    from distributed.master import run_cluster
    r = run_cluster(MINI, str(tmp_path / "f.evt"), workers=2, params={"period": 8.0}, lease_s=4.0, die_after={0: 1})
    assert r["lec"]["status"] == "EQUIVALENT" and r["cluster"]["retries"] >= 1 and max(p["attempts"] for p in r["partitions"]) >= 2


@needs_native
def test_cluster_boundary_miter_catches_a_miswired_stitch(tmp_path):
    from distributed.master import run_cluster
    r = run_cluster(MINI, str(tmp_path / "w.evt"), workers=2, params={"period": 8.0, "miswire": 1})
    assert r["lec"]["status"] != "EQUIVALENT" and r["lec"]["boundary_miter"]["verdict"] == 0


def _accept_quiet(ls):
    try:
        ls.accept()
    except Exception:
        pass


def test_wire_protocol_roundtrip_without_pickle():
    import threading
    from distributed.protocol import connect, listen, recv_msg, send_msg
    key = b"k" * 16; ls = listen("127.0.0.1", 0, key); port = ls.address[1]; got = {}
    def srv():
        c = ls.accept(); got["m"] = recv_msg(c); send_msg(c, {"op": "ack"}, [b"x" * 100000]); c.close()
    t = threading.Thread(target=srv); t.start()
    c = connect("127.0.0.1", port, key); send_msg(c, {"op": "push", "n": 3}, [b"abc", b""]); h, blobs = recv_msg(c); t.join()
    assert got["m"] == ({"op": "push", "n": 3}, [b"abc", b""]) and h == {"op": "ack"} and blobs == [b"x" * 100000]
    from multiprocessing.connection import AuthenticationError
    with pytest.raises((AuthenticationError, EOFError, ConnectionError, OSError)):
        ls2 = listen("127.0.0.1", 0, key); threading.Thread(target=lambda: (lambda: ls2.accept())() if False else _accept_quiet(ls2), daemon=True).start(); connect("127.0.0.1", ls2.address[1], b"wrong-key-wrong!")
