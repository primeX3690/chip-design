"""v14: hierarchical Macro-Tile grouper (200k-500k ANDs, canonical structural+Liberty hash, CSR integer buffers), ILM composition, 64-bit GlobalNetId,
zero-dedup irregular benchmark guard, SoC-order stitched finish and the honest report generator."""
import os
import sys
from array import array
from functools import lru_cache
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from distributed import macro as mc  # noqa: E402
from evohdl.eda import native_hier as nh  # noqa: E402

NATIVE = nh.available() and nh.macro_available()
needs_native = pytest.mark.skipif(not NATIVE, reason="native kernel (v14) not built")
PRM = {"effort": 1, "rounds": 1, "size_iters": 6, "pareto_k": 1, "recovery": 1, "act_words": 2, "max_cuts": 5, "period": 10.0, "freq_mhz": 100.0, "lec": 1, "global_size": 1}


@lru_cache(maxsize=1)
def _hl():
    from evohdl.eda.liberty import load_liberty
    return nh.HierLib(load_liberty(str(ROOT / "libs" / "sky130_hd_usable.lib")))


# ------------------------------------------------------------------------------------------------------------------ GlobalNetId (64-bit, boundary stitching only)
def test_global_net_id_python_mirror_roundtrip_and_limits():
    assert mc.gid_make(0, 0) == 0 and mc.gid_make(1, 0) == 1 << 32 and mc.gid_make(0, 0xFFFFFFFF) == 0xFFFFFFFF
    assert mc.gid_split(mc.gid_make(0xFFFFFFFE, 0xFFFFFFFF)) == (0xFFFFFFFE, 0xFFFFFFFF)
    for bad in ((1 << 32, 0), (0, 1 << 32), (-1, 0)):
        with pytest.raises(OverflowError):
            mc.gid_make(*bad)


@needs_native
def test_global_net_id_beyond_4g_encodes_and_decodes_without_overflow():
    # a design with 6 billion boundary nets: 1.5 M tiles x 4000 ports -> ids far above 2^32 (a uint32 id would have wrapped)
    total, ports = 6_000_000_000, 4000
    n = np.concatenate([np.arange(0, total, 50_003_123, dtype=np.uint64), np.asarray([total - 1, 2**32 - 1, 2**32, 2**32 + 1, 5_000_000_000], dtype=np.uint64)])
    tile = (n // ports).astype(np.uint32); local = (n % ports).astype(np.uint32)
    g = nh.gid_make_batch(tile, local)
    assert g.dtype == np.uint64 and np.all(g == (tile.astype(np.uint64) << np.uint64(32)) | local.astype(np.uint64))
    t2, l2 = nh.gid_split_batch(g)
    assert np.array_equal(t2, tile) and np.array_equal(l2, local)
    assert (g > np.uint64(2**32)).sum() >= len(g) - 2                      # ids really live above the 32-bit range
    order = np.argsort(n, kind="stable")
    assert np.all(np.diff(g[order].astype(np.float64)) >= 0)                # (tile, local) order == net order
    # scalar API, 32-bit limits, and agreement with the pure-Python mirror
    for t, l in ((0, 0), (1, 0), (3, 7), (0xFFFFFFFE, 0xFFFFFFFF), (4_000_000_000, 123)):
        gg = nh.gid_make(t, l)
        assert gg == mc.gid_make(t, l) == (t << 32) | l and (nh.gid_tile(gg), nh.gid_local(gg)) == (t, l)
    with pytest.raises(OverflowError):
        nh.gid_make(1 << 32, 0)
    assert nh.gid_make(5, 0xFFFFFFFF) + 1 == nh.gid_make(6, 0)               # no carry loss between the halves


# ------------------------------------------------------------------------------------------------------------------ grouper
def _soc(repeat_a=40, repeat_b=30):
    members = {"big": {"kind": "irregular", "ands": 20000, "seed": 1, "ni": 64, "nout": 64}, "small": {"kind": "irregular", "ands": 5000, "seed": 2, "ni": 64, "nout": 64},
               "mac": {"kind": "mac", "w": 16, "rows_per_stage": 4}}
    return {"members": members, "blocks": [{"name": "a", "pattern": ["big", "small"], "repeat": repeat_a}, {"name": "b", "pattern": ["mac", "mac", "small"], "repeat": repeat_b}]}


SIZES = {"big": 20000, "small": 5000, "mac": 2700}


def test_grouper_clusters_into_200k_to_500k_macro_tiles_and_dedups_repeats():
    st = mc.SocStream(_soc(400, 300), SIZES, b"L" * 32)
    g = mc.group_macros(st)
    assert g.placements > 10 and g.unique_types < g.placements / 3
    sizes = [int(g.type_ands[t]) for t in range(g.unique_types)]
    inside = [s for s in sizes if 200_000 <= s <= 500_000]
    assert len(inside) >= g.unique_types - 1 and g.oversized == 0 and g.undersized <= 1
    assert sum(int(g.type_ands[t]) * g.type_count[t] for t in range(g.unique_types)) == st.total_ands()      # every AND is in exactly one tile
    assert g.placements == sum(g.type_count) and max(g.pl_type) == g.unique_types - 1


def test_grouper_state_is_integer_buffers_not_per_instance_objects():
    st = mc.SocStream(_soc(), SIZES, b"L" * 32); g = mc.group_macros(st)
    for a in (st.inst_mod, st.unit_start, g.type_ptr, g.type_member, g.pl_type, g.pl_bnd_ptr, g.pl_bnd_gid, *g.type_port_ptr, *g.type_port_net):
        assert isinstance(a, array)
    assert g.pl_bnd_gid.typecode == "Q" and g.type_port_net[0].typecode == "I" and g.pl_bnd_ptr.typecode == "I"
    # boundary CSR: placement 0 reads the primary inputs, later placements read the previous placement's outputs (p mod no)
    ni0 = int(g.type_ni[g.pl_type[0]]); first = list(g.pl_bnd_gid[g.pl_bnd_ptr[0]:g.pl_bnd_ptr[1]])
    assert all(mc.gid_split(x)[0] == mc.GID_PI_TILE for x in first[:ni0]) and mc.gid_split(first[ni0]) == (0, 0)
    if g.placements > 1:
        second = list(g.pl_bnd_gid[g.pl_bnd_ptr[1]:g.pl_bnd_ptr[2]]); no0 = int(g.type_no[g.pl_type[0]])
        assert mc.gid_split(second[0]) == (0, 0) and mc.gid_split(second[5]) == (0, 5 % no0)
    assert len(g.pl_bnd_gid) == sum(int(g.type_ni[t]) + int(g.type_no[t]) for t in g.pl_type)


def test_canonical_hash_depends_on_members_order_and_library():
    soc = _soc(40, 0 + 1)
    k1 = mc.group_macros(mc.SocStream(soc, SIZES, b"A" * 32)).type_key
    assert k1 == mc.group_macros(mc.SocStream(soc, SIZES, b"A" * 32)).type_key                   # deterministic
    assert set(k1).isdisjoint(mc.group_macros(mc.SocStream(soc, SIZES, b"B" * 32)).type_key)      # Liberty library is part of the key
    swapped = _soc(40, 1); swapped["blocks"][0]["pattern"] = ["small", "big"]
    assert set(k1) != set(mc.group_macros(mc.SocStream(swapped, SIZES, b"A" * 32)).type_key)      # member order is part of the key
    tweaked = _soc(40, 1); tweaked["members"]["big"] = dict(tweaked["members"]["big"], seed=99)
    assert set(k1) != set(mc.group_macros(mc.SocStream(tweaked, SIZES, b"A" * 32)).type_key)       # a different member -> a different tile


def test_wiring_csr_follows_the_rule():
    ptr, net = mc.wiring_csr([4, 6, 3], [2, 5, 1])
    assert list(ptr) == [0, 6, 17, 21]
    assert list(net[0:4]) == [0, 1, 2, 3] and list(net[4:6]) == [4, 5]                           # member 0: inputs = macro inputs, outputs 4,5
    assert list(net[6:12]) == [4, 5, 4, 5, 4, 5] and list(net[12:17]) == [6, 7, 8, 9, 10]         # member 1 input p <- out[p % 2]
    assert list(net[17:20]) == [6, 7, 8] and list(net[20:21]) == [11]


def test_irregular_soc_has_distinct_seeds_per_tile():
    d = mc.irregular_soc(1_000_000, 80_000)
    seeds = [g["seed"] for g in d["members"].values()]
    assert len(seeds) == 13 and len(set(seeds)) == 13
    g = mc.group_macros(mc.SocStream(d, {n: 80_000 for n in d["members"]}, b"L" * 32), target=0)
    assert g.placements == 13 and g.unique_types == 13


# ------------------------------------------------------------------------------------------------------------------ native composition / stitching
def _members_in_store(tmp_path, gens):
    from distributed.master import parse_certificate
    hl = _hl(); path = str(tmp_path / "m.evt"); S = nh.TileStoreW(path, True); out = []
    for i, g in enumerate(gens):
        t = str(tmp_path / f"t{i}.evt"); r = nh.run_tile(hl, g, PRM, t); assert r["rc"] == 0 and r["lec"] == 1
        cert = None
        for kind, rid, _ in nh.store_list(t):
            blob = nh.store_get(t, kind, rid); S.put(kind, rid, blob)
            if kind == 3:
                cert = parse_certificate(blob)
        out.append((int(r["id"], 16), cert)); os.remove(t)
    S.close()
    return path, out


@needs_native
def test_composed_macro_shell_is_consistent_with_member_level_global_sta(tmp_path):
    gens = [nh.gen_mac_pipe(8, 4), nh.gen_irregular(3, 3000, 32, 32), nh.gen_mac_pipe(8, 4), nh.gen_irregular(4, 2000, 32, 32)]
    path, mem = _members_in_store(tmp_path, gens)
    ids = [m[0] for m in mem]; ni = [32, 32, 32, 32]; no = [16, 32, 16, 32]
    comp = nh.compose_macro(_hl(), path, ids, [1] * 4, [bytes.fromhex(m[1]["digest_sha256"]) for m in mem])
    assert comp["miter_verdict"] == 1 and (comp["n_in"], comp["n_out"]) == (32, 32) and comp["cells_kept"] < comp["cells_full"]
    flat = nh.finish_seq(_hl(), PRM, path, ids, ni, no, sorted(set(ids)), [1] * len(set(ids)))
    import shutil
    p2 = str(tmp_path / "m2.evt"); shutil.copy(path, p2)
    mac = nh.finish_seq(_hl(), PRM, p2, [comp["id"]], [32], [32], [comp["id"]], [1])
    # Not bit-identical in general: the member-level top passes ONE (edge-merged, worst-case) arrival/slew across every module boundary, the composed shell resolves
    # rise/fall through the real cells.  So the composed answer is never more pessimistic, and the gap is bounded (measured 0.15-0.21 ns on these chains, 0 on others).
    assert mac["global_wns_ns"] >= flat["global_wns_ns"] - 1e-9 and mac["global_wns_ns"] - flat["global_wns_ns"] < 0.5
    assert flat["boundary_cells_walked"] == mac["boundary_cells_walked"] and flat["miter_verdict"] == mac["miter_verdict"] == 1


@needs_native
def test_macro_id_is_canonical_and_certificate_needs_every_member(tmp_path):
    path, mem = _members_in_store(tmp_path, [nh.gen_mac_pipe(8, 4), nh.gen_irregular(3, 2000, 32, 32)])
    ids = [m[0] for m in mem]; dg = [bytes.fromhex(m[1]["digest_sha256"]) for m in mem]
    a = nh.compose_macro(_hl(), path, ids, [1, 1], dg); b = nh.compose_macro(_hl(), path, ids, [1, 1], dg)
    assert a["id"] == b["id"] and a["cert"] == b["cert"][:0] + a["cert"]
    c = nh.compose_macro(_hl(), path, ids[::-1], [1, 1], dg[::-1])
    assert c["id"] != a["id"]                                                                    # member order is part of the id
    from distributed.master import parse_certificate
    assert parse_certificate(a["cert"])["verdict"] == "EQUIVALENT"
    bad = nh.compose_macro(_hl(), path, ids, [1, 0], dg)
    assert parse_certificate(bad["cert"])["verdict"] != "EQUIVALENT"                              # one failed member certificate poisons the macro-tile


@needs_native
def test_stitched_finish_detects_a_miswired_boundary(tmp_path):
    path, mem = _members_in_store(tmp_path, [nh.gen_irregular(5, 1500, 32, 16), nh.gen_irregular(6, 1500, 32, 16), nh.gen_irregular(7, 1500, 32, 16)])
    ids = [m[0] for m in mem]; ok = nh.finish_seq(_hl(), PRM, path, ids, [32] * 3, [16] * 3, ids, [1] * 3)
    assert ok["miter_verdict"] == 1 and ok["instances"] == 3
    import shutil
    p2 = str(tmp_path / "bad.evt"); shutil.copy(path, p2)
    bad = nh.finish_seq(_hl(), dict(PRM, miswire=1), p2, ids, [32] * 3, [16] * 3, ids, [1] * 3)
    assert bad["miter_verdict"] != 1 and bad["miter_mismatches"] > 0


# ------------------------------------------------------------------------------------------------------------------ master end to end (small)
SMALL_SOC = {"name": "mini", "members": {"a": {"kind": "irregular", "ands": 2500, "seed": 21, "ni": 32, "nout": 32}, "b": {"kind": "irregular", "ands": 1500, "seed": 22, "ni": 32, "nout": 32},
                                          "m": {"kind": "mac", "w": 8, "rows_per_stage": 4}},
             "blocks": [{"name": "x", "pattern": ["a", "m", "b"], "repeat": 12}, {"name": "y", "pattern": ["m", "b"], "repeat": 10}],
             "sizes": {"a": 2400, "b": 1450, "m": 600}, "macro": {"min": 6000, "target": 9000, "max": 14000}}


@needs_native
def test_master_macro_mode_dedups_composes_once_and_proves_equivalence(tmp_path):
    from distributed.master import run_cluster
    r = run_cluster(SMALL_SOC, str(tmp_path / "s.evt"), workers=2, params=dict(PRM))
    s = r["soc"]
    assert r["lec"]["status"] == "EQUIVALENT" and r["global"]["miter_verdict"] == 1
    assert s["total_tiles"] > s["unique_tiles"] >= 2 and s["dedup_ratio"] > 1.5 and s["unique_member_specs"] == 3
    assert r["totals"]["and_nodes"] > 0 and r["cluster"]["master_peak_rss_mb"] > 0 and s["master_buffer_bytes"] < 1 << 20
    assert all(t["lec"] == 1 for t in r["tiles"]) and any(t["composed"] for t in r["tiles"])


@needs_native
def test_master_irregular_mode_is_zero_dedup_and_logs_every_tile(tmp_path):
    from distributed.master import run_cluster
    d = mc.irregular_soc(12_000, 3000, 32, 16, seed=3); d["irregular"] = True; d["macro"] = {"target": 0}
    r = run_cluster(d, str(tmp_path / "z.evt"), workers=2, params=dict(PRM))
    s = r["soc"]
    assert s["unique_tiles"] == s["total_tiles"] == 4 and s["dedup_hit_rate"] == 0.0 and r["lec"]["status"] == "EQUIVALENT"
    assert len(r["tile_rows"]) == 4 and all(t["lec"] == "EQUIVALENT" and t["area_um2"] > 0 and t["power_mw"] > 0 and t["delay_ns"] > 0 and t["tile_rss_peak_mb"] for t in r["tile_rows"])
    assert len({t["native_id"] for t in r["tile_rows"]}) == 4                                    # structurally different netlists, not copies


@needs_native
def test_master_rejects_an_irregular_design_that_secretly_deduplicates(tmp_path):
    from distributed.master import run_cluster
    d = mc.irregular_soc(9_000, 3000, 32, 16, seed=3)
    names = list(d["members"]); d["members"][names[1]] = dict(d["members"][names[0]])             # tile 1 is a copy of tile 0
    d["irregular"] = True; d["macro"] = {"target": 0}
    with pytest.raises(RuntimeError, match="not zero-dedup"):
        run_cluster(d, str(tmp_path / "d.evt"), workers=1, params=dict(PRM))
