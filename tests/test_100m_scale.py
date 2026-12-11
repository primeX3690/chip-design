"""Check the archived 100M run and exercise local cluster artifact staging."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from distributed.macro import irregular_soc
from distributed.master import Master
from evohdl.eda import native_hier


ROOT = Path(__file__).resolve().parents[1]
MOCK_S3_WORKER = """
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

from distributed import worker

staging = Path(sys.argv.pop(1))

def mock_aws(args, *, check):
    cli, service, operation, source, destination, quiet = args
    assert (cli, service, operation, quiet, check) == ("aws", "s3", "cp", "--only-show-errors", True)
    tile = Path(source)
    assert destination == f"s3://evohdl-test/staging/{tile.name}"
    shutil.copyfile(tile, staging / tile.name)

# Keep the worker's upload queue and command construction active in this process.
worker.subprocess = SimpleNamespace(run=mock_aws)
worker.shutil = SimpleNamespace(which=lambda name: name if name == "aws" else None)
raise SystemExit(worker.main())
"""


def test_verified_100m_irregular_benchmark():
    path = ROOT / "benchmarks" / "scale_v15_irregular_100m.json"
    run = json.loads(path.read_text(encoding="utf-8"))

    assert run["requested_ands"] == 100_000_000
    assert run["and_nodes"] >= run["requested_ands"]
    assert run["local_workers"] == 4 and run["ilm_only"]
    assert run["tiles"] == run["unique_tiles"] > 0
    assert run["regions"] == run["unique_regions"] > 1
    assert 0 < run["master_peak_rss_mb"] < 500
    assert len(run["worker_peak_rss_mb"]) == run["local_workers"]
    assert all(0 < rss < 300 for rss in run["worker_peak_rss_mb"].values())
    assert 0 < run["l2_cells"] < min(run["l1_cells"], 20_000_000)
    assert run["lec_status"] == "EQUIVALENT"
    assert {tier: result["status"] for tier, result in run["lec"].items()} == dict.fromkeys(
        ("leaf", "local", "inter_region"), "EQUIVALENT"
    )
    assert run["lec"]["inter_region"]["pairs"] > 0
    assert run["checks"] and all(run["checks"].values())


def test_external_worker_loopback_with_mock_s3_staging(tmp_path):
    if not native_hier.regions_available():
        pytest.skip("requires the v15 native kernel")

    design = irregular_soc(6000, 1500, 32, 16)
    design.update(macro={"target": 0}, irregular=True, region_tiles=2)
    cache = tmp_path / "cache"
    staging = tmp_path / "staging"
    cache.mkdir()
    staging.mkdir()
    master = Master(
        design, str(tmp_path / "master.evt"), keep_mapped=False,
        params={"period": 10, "effort": 0, "size_iters": 2, "greedy_polish": False, "global_size": 0},
    )
    host, port = master.address
    assert host == "127.0.0.1"
    cmd = [
        sys.executable, "-c", MOCK_S3_WORKER, str(staging),
        "--connect", f"{host}:{port}", "--id", "loopback-worker",
        "--cache-dir", str(cache), "--s3-sync", "s3://evohdl-test/staging",
    ]
    env = {**os.environ, "EVOHDL_CLUSTER_KEY": master.authkey.hex()}
    with (tmp_path / "worker.log").open("w+", encoding="utf-8") as log:
        worker = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            result = master.run(workers=0, timeout=90)
            status = worker.wait(timeout=30)
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait()
        log.seek(0)
        assert status == 0, log.read()

    assert result["lec"]["status"] == "EQUIVALENT"
    assert result["soc"]["regions"] == 2
    assert result["soc"]["unique_tiles"] == result["soc"]["total_tiles"] == 4
    assert set(result["cluster"]["worker_peak_rss_mb"]) == {"loopback-worker"}
    artifacts = list(staging.glob("*.evt"))
    assert len(artifacts) == result["soc"]["unique_tiles"]
    staged_ilms = set()
    for path in artifacts:
        assert native_hier.verify_store(str(path)) == 3
        records = native_hier.store_extents(str(path))
        assert {kind for kind, _, _, _ in records} == {1, 2, 3}
        staged_ilms.update(record_id for kind, record_id, _, _ in records if kind == 2)
    master_records = native_hier.store_extents(master.store_path)
    assert all(kind != 1 for kind, _, _, _ in master_records)
    master_ilms = {record_id for kind, record_id, _, _ in master_records if kind == 2}
    assert len(staged_ilms) == len(artifacts)
    assert staged_ilms <= master_ilms
    assert not list(cache.iterdir())
