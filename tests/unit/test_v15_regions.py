from pathlib import Path

import pytest

from distributed.macro import irregular_soc
from distributed.master import run_cluster
from distributed.protocol import DESCRIPTOR, pack_generator, unpack_generator
from evohdl.eda import native


def test_generator_descriptor_round_trip():
    gen = {"kind": "irregular", "seed": (1 << 60) + 3, "ands": 1600, "ni": 32, "nout": 16,
           "reg_every": 100, "regs_rank": 32}
    payload = pack_generator(gen)
    assert len(payload) == DESCRIPTOR.size
    assert unpack_generator(payload) == gen


@pytest.mark.parametrize("miswire,local,top", [
    (0, "EQUIVALENT", "EQUIVALENT"),
    (1, "EQUIVALENT", "NOT_EQUIVALENT"),
    (2, "NOT_EQUIVALENT", "UNKNOWN"),
])
def test_region_proof_and_shard_cleanup(tmp_path, miswire, local, top):
    kernel = native.load()
    if kernel is None or not hasattr(kernel, "evo_hier_finish_regions"):
        pytest.skip("requires v15 native kernel")
    design = irregular_soc(9_000, 1500, 32, 16)
    design.update(macro={"target": 0}, irregular=True, region_tiles=3)
    shared = tmp_path / "shared"
    shared.mkdir()
    result = run_cluster(design, str(tmp_path / "tiles.evt"), workers=2, shared_dir=shared,
                         params={"period": 10, "effort": 0, "size_iters": 2, "greedy_polish": False,
                                 "global_size": 1, "miswire": miswire})
    assert result["soc"]["regions"] == 2
    assert result["soc"]["unique_tiles"] == result["soc"]["total_tiles"] == 6
    assert result["totals"]["l2_cells"] < result["totals"]["l1_cells"]
    proof = result["lec"]["tiers"]
    assert proof["leaf"]["status"] == "EQUIVALENT"
    assert proof["local"]["status"] == local
    assert proof["inter_region"]["status"] == top
    if miswire == 0:
        assert proof["inter_region"]["pairs"] == 2 * 32 + 16
        assert result["global"]["size_rounds"] >= 1
    assert not list(Path(tmp_path).glob("boundary-*"))
    assert not list(shared.iterdir())
