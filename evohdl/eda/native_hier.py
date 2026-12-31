"""
native_hier.py -- ctypes glue for the v12 out-of-core hierarchical flow (native/tile_store, ilm, hlec, tile_flow, power, simd).

    hl = HierLib(lib)                                   # Liberty -> map library + timing library + power data + library hash
    run_hier(hl, {"mode": 0, "total_ands": 100_000_000, ...}, "build/tiles.evt")     # Mode A / Mode B of scripts/scale_100m.py
    run_tile(hl, nat_aig, params, store_path)           # one tile through optimise / power-aware map / size / LEC / ILM / store
    gen_mac_pipe(w, rows) / gen_irregular(seed, ands, ni, nout)    # generators (C++ arena, no per-node Python objects)
    activity(nat, ...)                                  # Monte-Carlo toggle rates of every AIG node

Parameter names are listed in PARAM_NAMES and MUST stay in the order of enum HierParam in native/tile_flow.hpp (tests check the count).
Everything needs the C++ kernel; without it `available()` is False and callers fall back / skip (EVOHDL_NATIVE=0 keeps the old flows untouched).
"""
from __future__ import annotations

import ctypes as C
import hashlib
import json
from typing import Dict, Optional

import numpy as np

from evohdl.eda import native
from evohdl.eda.native import NativeAig

PARAM_NAMES = [
    "effort", "rounds", "min_gain", "max_cuts", "recovery", "pareto_k", "delay_slack", "map_target", "period", "unc", "in_slew", "wire_cap",
    "size_target", "size_iters", "area_per_delay", "lr_W", "lr_eta", "vdd", "freq_mhz", "leak_scale", "w_power", "sz_w_power", "cut_w_delay",
    "act_words", "act_beta", "act_settle", "conflict", "lec", "jobs", "mode", "total_ands", "tile_ands", "seed", "mac_w", "rows_per_stage",
    "ni", "nout", "reg_every", "regs_rank", "fault", "rss_limit_mb", "est_bytes_per_and", "global_size", "global_cache_mb", "evict", "max_tiles", "miswire",
    "triple_win",
]
_LEAK = {"1nw": 1e-3, "1pw": 1e-6, "1uw": 1.0, "1mw": 1e3, "1w": 1e6}
_bound = False


def available() -> bool:
    lib = native.load()
    return lib is not None and hasattr(lib, "evo_hier_run")


def _bind():
    global _bound
    if _bound:
        return native.load()
    L = native.load()
    if L is None or not hasattr(L, "evo_hier_run"):
        raise native.Unsupported("the native kernel was built without the v12 hierarchical flow (rebuild: sh native/build.sh)")
    vp, i32, f64, c_char_p = C.c_void_p, C.c_int, C.c_double, C.c_char_p
    L.evo_hlib_new.restype = vp
    L.evo_hlib_new.argtypes = [vp, vp, i32, vp, i32, i32, vp, vp]
    L.evo_hlib_free.argtypes = [vp]
    L.evo_hier_run.restype = i32
    L.evo_hier_run.argtypes = [vp, vp, c_char_p, c_char_p, i32, c_char_p, i32]
    L.evo_tile_run.restype = i32
    L.evo_tile_run.argtypes = [vp, vp, vp, c_char_p, c_char_p, i32]
    if hasattr(L, "evo_tile_run_lr"):
        L.evo_tile_run_lr.restype = i32
        L.evo_tile_run_lr.argtypes = L.evo_tile_run.argtypes
    L.evo_hier_nparams.restype = i32
    L.evo_hier_default_params.argtypes = [vp]
    L.evo_gen_mac_pipe.restype = vp
    L.evo_gen_mac_pipe.argtypes = [i32, i32]
    L.evo_gen_irregular.restype = vp
    L.evo_gen_irregular.argtypes = [C.c_uint64, i32, i32, i32, i32, i32]
    L.evo_maplib_set_power.argtypes = [vp, i32, vp, vp]
    L.evo_aig_activity.argtypes = [vp, i32, f64, i32, C.c_uint64, vp]
    L.evo_map_pw.restype = vp
    L.evo_map_pw.argtypes = [vp, vp, vp, i32, i32, i32, f64, f64, i32, vp, f64, f64, f64, f64]
    L.evo_size_pw.restype = i32
    L.evo_size_pw.argtypes = [vp, vp, vp, f64, f64, f64, f64, f64, i32, f64, i32, i32, f64, f64, vp, f64, f64, f64, vp]
    L.evo_power_report.argtypes = [vp, vp, vp, vp, f64, f64, f64, vp]
    L.evo_store_verify.restype = C.c_long
    L.evo_store_verify.argtypes = [c_char_p]
    L.evo_simd_avx2.restype = i32
    L.evo_nldm_batch.argtypes = [i32, vp, i32, vp, i32, vp, vp, vp, vp, i32]
    L.evo_npn_sig_batch.argtypes = [i32, vp, vp, vp, i32]
    L.evo_tt_and_pol.argtypes = [i32, vp, vp, vp, vp, vp, i32]
    L.evo_store_open.restype = vp
    L.evo_store_open.argtypes = [c_char_p, i32]
    L.evo_store_put.restype = i32
    L.evo_store_put.argtypes = [vp, i32, C.c_uint64, vp, C.c_size_t]
    L.evo_store_close.restype = i32
    L.evo_store_close.argtypes = [vp]
    L.evo_store_get.restype = C.c_long
    L.evo_store_get.argtypes = [c_char_p, i32, C.c_uint64, vp, C.c_size_t]
    L.evo_store_list.restype = C.c_long
    L.evo_store_list.argtypes = [c_char_p, vp, vp, vp, C.c_long]
    L.evo_hier_finish.restype = i32
    L.evo_hier_finish.argtypes = [vp, vp, c_char_p, i32, vp, vp, vp, vp, vp, vp, c_char_p, i32, c_char_p, i32]
    if hasattr(L, "evo_macro_compose"):                                   # v14: macro-tiles + GlobalNetId
        L.evo_gid_make.restype = C.c_uint64
        L.evo_gid_make.argtypes = [C.c_uint32, C.c_uint32]
        L.evo_gid_tile.restype = C.c_uint32
        L.evo_gid_tile.argtypes = [C.c_uint64]
        L.evo_gid_local.restype = C.c_uint32
        L.evo_gid_local.argtypes = [C.c_uint64]
        L.evo_gid_make_batch.argtypes = [C.c_long, vp, vp, vp]
        L.evo_gid_split_batch.argtypes = [C.c_long, vp, vp, vp]
        L.evo_macro_compose.restype = i32
        L.evo_macro_compose.argtypes = [c_char_p, vp, i32, vp, vp, vp, vp, vp, vp, c_char_p, i32, c_char_p, i32]
        L.evo_hier_finish_seq.restype = i32
        L.evo_hier_finish_seq.argtypes = [vp, vp, c_char_p, i32, vp, vp, vp, i32, vp, vp, c_char_p, i32, c_char_p, i32]
        L.evo_sizeof_certificate.restype = i32
    if hasattr(L, "evo_hier_finish_regions"):
        L.evo_macro_compose_open.restype = i32
        L.evo_macro_compose_open.argtypes = [vp, *L.evo_macro_compose.argtypes[1:]]
        L.evo_store_extents.restype = C.c_long
        L.evo_store_extents.argtypes = [c_char_p, vp, C.c_long]
        L.evo_hier_finish_regions.restype = i32
        L.evo_hier_finish_regions.argtypes = [vp, vp, c_char_p, c_char_p, i32, i32, vp, vp, vp, i32, vp, vp, vp, c_char_p, i32, c_char_p, i32]
    L.evo_rss_now.restype = C.c_size_t
    L.evo_rss_peak.restype = C.c_size_t
    _bound = True
    return L


def simd_enabled() -> bool:
    return bool(_bind().evo_simd_avx2())


def rss_mb() -> tuple:
    L = _bind()
    return L.evo_rss_now() / 1048576.0, L.evo_rss_peak() / 1048576.0


def _p(a: np.ndarray):
    return a.ctypes.data_as(C.c_void_p)


def library_hash(lib) -> bytes:
    """SHA-256 over everything that decides a cell's function and timing: names, areas, leakage, pin caps, pin lists and every timing table."""
    h = hashlib.sha256()
    h.update(b"evohdl-lib-v1" + lib.name.encode())
    for n in sorted(lib.cells):
        c = lib.cells[n]
        h.update(f"|{n}|{c.area!r}|{c.leakage!r}|{c.is_ff}|{','.join(c.input_pins)}>{','.join(c.output_pins)}".encode())
        for pn in sorted(c.pins):
            pin = c.pins[pn]
            h.update(f":{pn}:{pin.capacitance!r}".encode())
            for arc in pin.arcs:
                for kn in sorted(arc.tables):
                    t = arc.tables[kn]
                    h.update(kn.encode()); h.update(repr((t.idx1, t.idx2, t.values)).encode())
    return h.digest()


class HierLib:
    """Handles + index maps the C++ tile flow needs for one Liberty library."""

    def __init__(self, lib, tm=None, *, power_priority=False):
        from evohdl.eda import native_sta
        from evohdl.eda.techmap import TechMapper
        L = _bind()
        self.lib = lib
        self.tm = tm or TechMapper(lib, objective="delay")
        self.ml = native._maplib_for(self.tm, power_aware=power_priority)
        self.tl = native_sta._tlib(lib)
        self.leak_scale = _LEAK.get(str(getattr(lib, "leakage_unit", "1nw")).lower(), 1e-3)
        ncell = len(self.ml.cells)
        pcap = np.zeros((ncell, 6)); leak = np.zeros(ncell)
        for i, c in enumerate(self.ml.cells):
            for j, pn in enumerate(c.input_pins[:6]):
                pcap[i, j] = c.pins[pn].capacitance
            leak[i] = c.leakage * self.leak_scale
        self._pw = (pcap, leak)
        L.evo_maplib_set_power(self.ml.h, ncell, _p(pcap), _p(leak))
        ml2tl = np.asarray([self.tl.cidx[c.name] for c in self.ml.cells], dtype=np.int32)
        ffs = self.lib.ff_cells()
        plain = [f for f in ffs if sorted(f.input_pins) == ["CLK", "D"] and f.output_pins == ["Q"]] or ffs
        self.ff_name = min(plain, key=lambda f: (f.area, f.name)).name if plain else None
        ff_tl = self.tl.cidx[self.ff_name] if self.ff_name else -1
        tt = np.zeros(len(self.tl.cell_names), dtype=np.uint64)
        for i, n in enumerate(self.tl.cell_names):
            try:
                v, _, isff = native._cell_tt(lib, n)
                tt[i] = 0 if isff else v
            except Exception:                  # cells without a plain boolean function (tie cells, macros): never instantiated by the mapper
                tt[i] = 0
        self.lib_hash = np.frombuffer(library_hash(lib), dtype=np.uint8).copy()
        self._keep = (ml2tl, tt)
        self.h = L.evo_hlib_new(self.ml.h, self.tl.h, ncell, _p(ml2tl), ff_tl, len(tt), _p(tt), _p(self.lib_hash))

    def __del__(self):
        try:
            if getattr(self, "h", None):
                native.load().evo_hlib_free(self.h)
        except Exception:
            pass


def default_params() -> Dict[str, float]:
    L = _bind()
    n = L.evo_hier_nparams()
    if n not in (len(PARAM_NAMES) - 1, len(PARAM_NAMES)):
        raise RuntimeError(f"PARAM_NAMES ({len(PARAM_NAMES)}) out of sync with native enum HierParam ({n})")
    a = np.zeros(n)
    L.evo_hier_default_params(_p(a))
    return dict(zip(PARAM_NAMES, a.tolist()))


def _vec(params: Optional[dict]) -> np.ndarray:
    d = default_params()
    for k, v in (params or {}).items():
        if k not in d:
            raise KeyError(f"unknown hierarchical-flow parameter {k!r}")
        d[k] = float(v)
    return np.asarray(list(d.values()), dtype=np.float64)


def run_hier(hl: HierLib, params: Optional[dict], store_path: str) -> dict:
    L = _bind()
    P = _vec(params)
    js = C.create_string_buffer(8192); er = C.create_string_buffer(1024)
    rc = L.evo_hier_run(hl.h, _p(P), str(store_path).encode(), js, len(js), er, len(er))
    if rc:
        raise RuntimeError("hierarchical flow failed: " + er.value.decode(errors="replace"))
    return json.loads(js.value.decode())


def run_tile(hl: HierLib, nat: NativeAig, params: Optional[dict], store_path: str, *, greedy_polish: bool = True) -> dict:
    L = _bind()
    P = _vec(params)
    js = C.create_string_buffer(4096)
    call = L.evo_tile_run if greedy_polish else L.evo_tile_run_lr
    rc = call(hl.h, nat.h, _p(P), str(store_path).encode(), js, len(js))
    out = json.loads(js.value.decode()) if js.value else {}
    out["rc"] = rc
    return out


def gen_mac_pipe(w: int = 16, rows_per_stage: int = 4) -> NativeAig:
    h = _bind().evo_gen_mac_pipe(w, rows_per_stage)
    return NativeAig(h, [f"a[{i}]" for i in range(w)] + [f"b[{i}]" for i in range(w)] + [f"c[{i}]" for i in range(2 * w)], [], [f"y[{i}]" for i in range(2 * w)])


def gen_irregular(seed: int, ands: int, ni: int = 128, nout: int = 64, reg_every: int = 300, regs_rank: int = 192) -> NativeAig:
    h = _bind().evo_gen_irregular(seed, ands, ni, nout, reg_every, regs_rank)
    return NativeAig(h, [f"i[{k}]" for k in range(ni)], [], [f"o[{k}]" for k in range(nout)])


def activity(nat: NativeAig, nwords: int = 4, beta: float = 0.2, settle: int = 3, seed: int = 1) -> np.ndarray:
    L = _bind()
    out = np.zeros(nat.info()["size"], dtype=np.float32)
    L.evo_aig_activity(nat.h, nwords, beta, settle, seed, _p(out))
    return out


def verify_store(path: str) -> int:
    """Number of records whose SHA-256 matches; -1 corrupt, -2 unreadable."""
    return int(_bind().evo_store_verify(str(path).encode()))


# ---------------------------------------------------------------------------------------------------------------- adaptive tile sizing
def host_ram_mb() -> float:
    """Physical RAM of the host in MB (0 when unknown)."""
    try:
        import os
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1048576.0
    except (ValueError, OSError, AttributeError):
        try:
            import psutil
            return psutil.virtual_memory().total / 1048576.0
        except Exception:
            return 0.0


def adaptive_tile_ands(jobs: int = 1, rss_limit_mb: float = 1200.0, host_mb: Optional[float] = None, base_mb: float = 110.0, margin_mb: float = 60.0) -> int:
    """Default Mode-B tile size for `jobs` concurrent tiles under an RSS limit.

    Measured model of this mapper (see docs/V12): peak ~ base (interpreter + Liberty, ~110 MB) + jobs * tile * ~2.1-2.3 KB/AND
    (1 x 486k tile: 1114 MB; 4 x 100k tiles: 1020 MB).  jobs == 1 -> the 500k cap; jobs > 1 -> the tile that keeps the predicted peak under the
    limit, and on hosts with <= 8 GB RAM clamped to 100k-200k (150k-200k for 2-3 jobs; 4 jobs only fit ~110k tiles).  Hosts with more RAM and a higher
    limit get larger tiles, never above 500k."""
    jobs = max(1, int(jobs))
    host = host_ram_mb() if host_mb is None else host_mb
    if jobs == 1:
        return 500_000
    fit = (rss_limit_mb - base_mb - margin_mb) / (jobs * 2.3e-3)           # KAND budget per tile -> ANDs
    fit = int(fit * 1000 / 1000.0) if fit > 0 else 0
    tile = fit
    if 0 < host <= 8192 + 512:                                                # <= 8 GB hosts: keep tiles in the 100k-200k band
        tile = min(tile, 200_000)
    tile = max(50_000, min(500_000, tile))
    return int(tile // 1000 * 1000)


# ---------------------------------------------------------------------------------------------------------------- tile store access (distributed layer)
TK_MAPPED, TK_ILM, TK_CERT, TK_BLOB = 1, 2, 3, 4


class TileStoreW:
    """Writable handle on a native tile store (the distributed master appends the records its workers push back)."""

    def __init__(self, path: str, create: bool = True):
        self._L = _bind()
        self.h = self._L.evo_store_open(str(path).encode(), 1 if create else 0)
        if not self.h:
            raise OSError(f"cannot open tile store {path}")

    def put(self, kind: int, rec_id: int, data) -> None:
        with memoryview(data).cast("B") as view:
            buf = C.c_char_p(data) if isinstance(data, bytes) else (C.c_char * len(view)).from_buffer(view)
            if self._L.evo_store_put(self.h, kind, rec_id, buf, len(view)):
                raise OSError("tile store write failed")

    def close(self) -> None:
        if self.h:
            rc = self._L.evo_store_close(self.h)
            self.h = None
            if rc:
                raise OSError("tile store close failed")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def store_get(path: str, kind: int, rec_id: int) -> Optional[bytes]:
    """Payload of a record of a closed store (None when absent)."""
    L = _bind()
    n = L.evo_store_get(str(path).encode(), kind, rec_id, None, 0)
    if n < 0:
        return None
    buf = (C.c_char * max(n, 1))()
    L.evo_store_get(str(path).encode(), kind, rec_id, buf, n)
    return bytes(buf[:n])


def finish_hier(hl: HierLib, params: Optional[dict], store_path: str, parts: list) -> dict:
    """Global ILM STA + boundary sizing + cut-point miter over a partitioned SoC whose tile records are already in `store_path`.
    parts: [{"id": int, "ni": int, "no": int, "chain_off": int, "count": int, "lec": 1|0|2}, ...]"""
    L = _bind()
    P = _vec(params)
    n = len(parts)
    ids = np.asarray([p["id"] for p in parts], dtype=np.uint64)
    ni = np.asarray([p["ni"] for p in parts], dtype=np.int32); no = np.asarray([p["no"] for p in parts], dtype=np.int32)
    co = np.asarray([p["chain_off"] for p in parts], dtype=np.int32); cnt = np.asarray([p["count"] for p in parts], dtype=np.int64)
    lec = np.asarray([p["lec"] for p in parts], dtype=np.int32)
    js = C.create_string_buffer(8192); er = C.create_string_buffer(1024)
    rc = L.evo_hier_finish(hl.h, _p(P), str(store_path).encode(), n, _p(ids), _p(ni), _p(no), _p(co), _p(cnt), _p(lec), js, len(js), er, len(er))
    if rc:
        raise RuntimeError("hierarchical finish failed: " + er.value.decode(errors="replace"))
    return json.loads(js.value.decode())


def store_list(path: str) -> list:
    """[(kind, id, size)] of every record of a closed store."""
    L = _bind()
    n = L.evo_store_list(str(path).encode(), None, None, None, 0)
    if n < 0:
        raise OSError(f"cannot read tile store {path}")
    k = np.zeros(max(n, 1), dtype=np.int32); i = np.zeros(max(n, 1), dtype=np.uint64); z = np.zeros(max(n, 1), dtype=np.uint64)
    L.evo_store_list(str(path).encode(), _p(k), _p(i), _p(z), n)
    return [(int(k[j]), int(i[j]), int(z[j])) for j in range(n)]


def store_extents(path: str) -> list:
    """Return (kind, id, offset, length) for mmap access to a closed tile file."""
    L = _bind()
    n = L.evo_store_extents(str(path).encode(), None, 0)
    if n < 0:
        raise OSError(f"cannot read tile store {path}")
    records = np.empty((n, 4), dtype=np.uint64)
    if n and L.evo_store_extents(str(path).encode(), _p(records), n) != n:
        raise OSError(f"tile store changed while reading {path}")
    return [tuple(map(int, row)) for row in records]


# ---------------------------------------------------------------------------------------------------------------- v14: GlobalNetId (top-level boundary stitching only)
GID_PI_TILE = 0xFFFFFFFF


def gid_make(tile_id: int, local_id: int) -> int:
    """GlobalNetId = (uint64(tile_id) << 32) | local_id  -- computed by the C++ header (native/global_id.hpp)."""
    if not (0 <= tile_id <= 0xFFFFFFFF and 0 <= local_id <= 0xFFFFFFFF):
        raise OverflowError("tile_id and local_id must each fit in 32 bits")
    return int(_bind().evo_gid_make(tile_id, local_id))


def gid_tile(g: int) -> int:
    return int(_bind().evo_gid_tile(g))


def gid_local(g: int) -> int:
    return int(_bind().evo_gid_local(g))


def gid_make_batch(tile: np.ndarray, local: np.ndarray) -> np.ndarray:
    t = np.ascontiguousarray(tile, dtype=np.uint32); l = np.ascontiguousarray(local, dtype=np.uint32)
    out = np.zeros(len(t), dtype=np.uint64)
    _bind().evo_gid_make_batch(len(t), _p(t), _p(l), _p(out))
    return out


def gid_split_batch(g: np.ndarray) -> tuple:
    g = np.ascontiguousarray(g, dtype=np.uint64); t = np.zeros(len(g), dtype=np.uint32); l = np.zeros(len(g), dtype=np.uint32)
    _bind().evo_gid_split_batch(len(g), _p(g), _p(t), _p(l))
    return t, l


def macro_available() -> bool:
    lib = native.load()
    return lib is not None and hasattr(lib, "evo_macro_compose")


def regions_available() -> bool:
    lib = native.load()
    return lib is not None and hasattr(lib, "evo_hier_finish_regions")


def compose_macro(hl: HierLib, store_path, members: list, lec: list, digests: list) -> dict:
    """Compose the stored member records (ids in chain order) into one macro-tile record: ILM shell = series composition, certificate = member
    certificates + intra-tile boundary miter.  digests: the 32-byte digest of each member certificate.  Returns the macro id (int), cert (bytes), stats."""
    L = _bind()
    k = len(members)
    m = np.asarray(members, dtype=np.uint64); lc = np.asarray(lec, dtype=np.int32); dg = np.frombuffer(b"".join(digests), dtype=np.uint8).copy()
    idv = np.zeros(1, dtype=np.uint64); st = np.zeros(10); cert = np.zeros(L.evo_sizeof_certificate(), dtype=np.uint8)
    det = C.create_string_buffer(512); er = C.create_string_buffer(1024)
    if isinstance(store_path, TileStoreW):
        call, store = L.evo_macro_compose_open, store_path.h
    else:
        call, store = L.evo_macro_compose, str(store_path).encode()
    rc = call(store, _p(hl.lib_hash), k, _p(m), _p(lc), _p(dg), _p(idv), _p(st), _p(cert), det, len(det), er, len(er))
    if rc:
        raise RuntimeError("macro-tile composition failed: " + er.value.decode(errors="replace"))
    names = ["cells_full", "ffs_full", "cells_kept", "ffs_kept", "n_in", "n_out", "miter_verdict", "miter_pairs", "shell_bytes", "ilm_reduction_pct"]
    out = dict(zip(names, st.tolist())); out.update(id=int(idv[0]), cert=bytes(cert), miter_detail=det.value.decode(errors="replace"))
    return out


def finish_seq(hl: HierLib, params: Optional[dict], store_path: str, ids, ni, no, uids, ulec) -> dict:
    """Global ILM STA + boundary sizing + cut-point miter over placements stitched in SoC order (input p <- previous output p mod no).
    ids/ni/no: per placement (uint64 / int32 buffers); uids/ulec: unique module ids and their certificate verdicts."""
    L = _bind()
    P = _vec(params)
    ids = np.ascontiguousarray(ids, dtype=np.uint64); ni = np.ascontiguousarray(ni, dtype=np.int32); no = np.ascontiguousarray(no, dtype=np.int32)
    uids = np.ascontiguousarray(uids, dtype=np.uint64); ulec = np.ascontiguousarray(ulec, dtype=np.int32)
    js = C.create_string_buffer(8192); er = C.create_string_buffer(1024)
    rc = L.evo_hier_finish_seq(hl.h, _p(P), str(store_path).encode(), len(ids), _p(ids), _p(ni), _p(no), len(uids), _p(uids), _p(ulec), js, len(js), er, len(er))
    if rc:
        raise RuntimeError("stitched finish failed: " + er.value.decode(errors="replace"))
    return json.loads(js.value.decode())


def finish_regions(hl: HierLib, params: Optional[dict], store_path: str, catalog: str, width: int,
                   ids, ni, no, uids, ulec, digests) -> dict:
    L = _bind()
    if not hasattr(L, "evo_hier_finish_regions"):
        raise native.Unsupported("rebuild the native kernel for region STA and LEC")
    P = _vec(params)
    ids = np.ascontiguousarray(ids, dtype=np.uint64)
    ni, no = (np.ascontiguousarray(v, dtype=np.int32) for v in (ni, no))
    uids = np.ascontiguousarray(uids, dtype=np.uint64)
    ulec = np.ascontiguousarray(ulec, dtype=np.int32)
    dg = np.frombuffer(b"".join(digests), dtype=np.uint8)
    if not len(ids) or len(ids) != len(ni) or len(ids) != len(no) or len(dg) != 32 * len(uids) or len(ulec) != len(uids):
        raise ValueError("invalid region descriptors")
    js = C.create_string_buffer(8192); er = C.create_string_buffer(1024)
    rc = L.evo_hier_finish_regions(hl.h, _p(P), str(store_path).encode(), str(catalog).encode(), width,
                                   len(ids), _p(ids), _p(ni), _p(no), len(uids), _p(uids), _p(ulec), _p(dg),
                                   js, len(js), er, len(er))
    if rc:
        raise RuntimeError("region finish failed: " + er.value.decode(errors="replace"))
    return json.loads(js.value.decode())


def put_region_ilm(store, flat, module_id, n_inputs, n_outputs):
    """Persist the timing shell of one mapped block and its protected instances."""
    lib = _bind()
    put = getattr(lib, "evo_region_put_ilm", None)
    if put is None:
        raise native.Unsupported("rebuild the native kernel for protected region ILMs")
    put.argtypes = [C.c_void_p] * 3 + [C.c_uint64, C.c_int, C.c_int] + [C.c_void_p] + [C.c_double] * 3 + [C.c_void_p]
    put.restype = C.c_int
    flags = np.asarray([any(a.upper() in {"KEEP", "DONT_TOUCH", "NO_RETIME"} for a in c.attributes)
                        for c in flat.comb], dtype=np.uint8)
    counts = np.zeros(3, dtype=np.int32)
    cons = flat.cons
    rc = put(store.h, flat.tl.h, flat.h, module_id, n_inputs, n_outputs, _p(flags) if flags.any() else None,
             cons.period, cons.input_transition, flat.wire_cap, _p(counts))
    if rc:
        raise ValueError(f"could not extract or store the protected region ILM (status {rc})")
    return dict(zip(("cells", "flops", "protected_comb_cells"), counts.tolist()))
