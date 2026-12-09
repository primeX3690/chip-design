"""Concurrent submission and verification. The local-process tests always run; HTTP and Celery tests need
`pip install -r api/requirements.txt`; the real Redis test needs EVOHDL_TEST_REDIS_URL and a running worker."""
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from api.backend import LocalBackend
from api.core import BadInput, validate

ROOT = Path(__file__).resolve().parent.parent
GOLD = (ROOT / "designs" / "seed" / "alu_basic.v").read_text()
BAD = GOLD.replace("? 1'b1 : 1'b0;", "? 1'b0 : 1'b0;")
BLIF = ".model t\n.inputs a b c\n.outputs y\n.names a b w\n11 1\n.names w c y\n1- 1\n-1 1\n.end\n"


def wait(backend, job_id, limit=240):
    end = time.time() + limit
    while time.time() < end:
        s = backend.status(job_id)
        if s["status"] in ("done", "failed"):
            return s
        time.sleep(0.1)
    raise AssertionError("job timed out")


def test_concurrent_jobs_on_worker_processes():
    b = LocalBackend(workers=2)
    try:
        jobs = [("optimize", {"netlist": GOLD, "top": "alu_basic", "effort": 1}),
                ("optimize", {"netlist": BLIF, "top": "t", "fmt": "blif", "effort": 1}),
                ("verify", {"golden": GOLD, "candidate": GOLD, "top": "alu_basic"}),
                ("verify", {"golden": GOLD, "candidate": BAD, "top": "alu_basic"}),
                ("optimize", {"netlist": "module x(; endmodule", "top": "x"})]
        with ThreadPoolExecutor(5) as pool:
            ids = list(pool.map(lambda j: b.submit(*j), jobs))
        assert len(set(ids)) == 5
        r = [wait(b, i) for i in ids]
        assert r[0]["result"]["verified"] and r[0]["result"]["netlist"] and r[0]["result"]["ppa"]["area_um2"] > 0
        assert r[1]["result"]["verified"] and ".model t" in r[1]["result"]["blif"]
        assert r[2]["result"]["status"] == "PASS" and r[3]["result"]["status"] == "FAIL"
        assert r[4]["status"] == "failed"
        assert b.status("nope") is None
    finally:
        b.close()


@pytest.mark.parametrize("netlist,top", [("", "t"), ("module t; endmodule", "t; shell"), ('`include "/etc/passwd"', "t")])
def test_hostile_input_is_rejected(netlist, top):
    with pytest.raises(BadInput):
        validate(netlist, top, "verilog")


def test_http_api(monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from api.main import app
    monkeypatch.delenv("EVOHDL_REDIS_URL", raising=False)
    monkeypatch.setenv("EVOHDL_API_TOKEN", "s3cret")
    with TestClient(app) as c:
        body = {"netlist": GOLD, "top": "alu_basic", "effort": 1}
        assert c.post("/optimize", json=body).status_code == 401
        h = {"X-API-Token": "s3cret"}
        job = c.post("/optimize", json=body, headers=h).json()["job_id"]
        for _ in range(1200):
            s = c.get(f"/status/{job}", headers=h).json()
            if s["status"] in ("done", "failed"):
                break
            time.sleep(0.2)
        assert s["status"] == "done" and s["result"]["verified"]
        v = c.post("/verify", json={"golden": GOLD, "candidate": BAD, "top": "alu_basic"}, headers=h)
        assert v.json()["status"] == "FAIL"
        assert c.get("/status/nope", headers=h).status_code == 404


def test_celery_task_eager():
    pytest.importorskip("celery")
    from api.worker import run
    r = run.apply(args=["verify", {"golden": GOLD, "candidate": BAD, "top": "alu_basic"}]).get()
    assert r["status"] == "FAIL"


@pytest.mark.skipif(not os.environ.get("EVOHDL_TEST_REDIS_URL"), reason="needs a live Redis and Celery worker")
def test_real_distributed_workers():
    from api.backend import CeleryBackend
    b = CeleryBackend(os.environ["EVOHDL_TEST_REDIS_URL"])
    ids = [b.submit("verify", {"golden": GOLD, "candidate": GOLD, "top": "alu_basic"}) for _ in range(8)]
    assert all(wait(b, i)["result"]["status"] == "PASS" for i in ids)
