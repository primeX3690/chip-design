"""
native.py -- bridge to the C++ kernel (native/, built as evohdl_native.so, loaded with ctypes; no pybind11 needed).

The kernel re-implements the hot loops of the flow in C++17: AIG strash / rewrite / refactor / resub / balance / SAT sweeping
(`optimize`) and the cut-based technology mapper (`map`). The Python implementations stay in the tree as the reference; set
EVOHDL_NATIVE=0 to force them. The shared library is looked up in this order:
    $EVOHDL_NATIVE_LIB  ->  <repo>/native/evohdl_native.so  ->  built on first use with g++ into ~/.cache/evohdl/
ctypes releases the GIL while a native call runs, so `--jobs N` can also use threads.
"""
from __future__ import annotations

import ctypes as C
import hashlib
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

from evohdl.eda.aig import Aig
from evohdl.eda.netlist import CONST0, CONST1, Netlist

_NATIVE_DIR = Path(__file__).resolve().parents[2] / "native"
_lib = None
_lock = threading.Lock()
_tried = False
_error = ""

K_C, K_I, K_L, K_A = 0, 1, 2, 3
_KIND_CH = ["c", "i", "l", "a"]
_CH_KIND = {"c": 0, "i": 1, "l": 2, "a": 3}
CK_LEAF, CK_INV, CK_WIRE, CK_CONST, CK_CELL = 0, 1, 2, 3, 4


def _src_hash() -> str:
    h = hashlib.sha256()
    for f in sorted(_NATIVE_DIR.glob("*.[ch]pp")):
        h.update(f.read_bytes())
    return h.hexdigest()[:16]


def _try_build() -> Optional[Path]:
    gxx = shutil.which("g++") or shutil.which("c++")
    if not gxx or not (_NATIVE_DIR / "api.cpp").exists():
        return None
    out_dir = Path(os.environ.get("EVOHDL_CACHE", Path.home() / ".cache" / "evohdl"))
    out_dir.mkdir(parents=True, exist_ok=True)
    mode = os.environ.get("EVOHDL_AVX2", "auto").lower()      # v12: "1" force, "0" scalar, "auto" (default) = AVX2 only when this CPU reports it
    want = mode in ("1", "on", "true") or (mode == "auto" and avx2_supported())
    base = [gxx, "-std=c++17", "-O3", "-shared", "-fPIC", "-pthread"]
    src = str(_NATIVE_DIR / "api.cpp")
    for avx2 in ([True, False] if want else [False]):          # AVX2 build first, scalar fallback if the compiler rejects it
        so = out_dir / f"evohdl_native_{_src_hash()}{'_avx2' if avx2 else ''}.so"
        if so.exists():
            return so
        flags = ["-mavx2", "-mpopcnt", "-ffp-contract=off"] if avx2 else []     # -ffp-contract=off: scalar and SIMD paths stay bit-identical
        r = subprocess.run(base + flags + ["-o", str(so), src], capture_output=True, text=True)
        if r.returncode == 0 and so.exists():
            return so
    return None


def avx2_supported() -> bool:
    """True when the host CPU advertises AVX2 (Linux /proc/cpuinfo); anything else -> scalar kernels."""
    try:
        with open("/proc/cpuinfo") as f:
            return any(l.startswith("flags") and " avx2" in l and " popcnt" in l for l in f)
    except OSError:
        return False


def _bind(lib):
    vp, i32, f64 = C.c_void_p, C.c_int, C.c_double
    P = C.POINTER
    lib.evo_version.restype = i32
    lib.evo_aig_import.restype = vp
    lib.evo_aig_import.argtypes = [i32, vp, vp, vp, i32, vp, i32, vp, vp, vp, i32, vp]
    lib.evo_aig_free.argtypes = [vp]
    lib.evo_aig_info.argtypes = [vp, vp]
    lib.evo_aig_export.argtypes = [vp, vp, vp, vp, vp, vp, vp]
    lib.evo_optimize.restype = vp
    lib.evo_optimize.argtypes = [vp, i32, i32, f64]
    for n in ("evo_balance", "evo_resub", "evo_fraig", "evo_cleanup"):
        getattr(lib, n).restype = vp
        getattr(lib, n).argtypes = [vp]
    lib.evo_rewrite.restype = vp
    lib.evo_rewrite.argtypes = [vp, i32, i32, i32, i32]
    lib.evo_maplib_new.restype = vp
    lib.evo_maplib_new.argtypes = [i32, vp, vp, i32, i32, i32, vp, vp, vp, vp]
    lib.evo_maplib_free.argtypes = [vp]
    lib.evo_map.restype = vp
    lib.evo_map.argtypes = [vp, vp, vp, i32, i32, i32]
    lib.evo_map_ex.restype = vp
    lib.evo_map_ex.argtypes = [vp, vp, vp, i32, i32, i32, f64, f64, i32]
    lib.evo_map_delays.argtypes = [vp, vp]
    lib.evo_map_status.restype = i32
    lib.evo_map_status.argtypes = [vp, vp]
    lib.evo_map_export.argtypes = [vp, vp, vp, vp, vp]
    lib.evo_map_free.argtypes = [vp]
    lib.evo_nl_to_aig.restype = vp
    lib.evo_nl_to_aig.argtypes = [i32, i32, vp, vp, vp, vp, i32, vp, i32, vp, vp, i32, vp]
    lib.evo_nl_toggles.restype = i32
    lib.evo_nl_toggles.argtypes = [i32, i32, vp, vp, vp, vp, i32, vp, i32, vp, vp, i32, vp, i32, i32, vp, vp]
    lib.evo_partition.restype = C.c_long
    lib.evo_partition.argtypes = [vp, i32, f64, i32, vp, vp]
    lib.evo_cec.restype = i32
    lib.evo_cec.argtypes = [vp, vp, C.c_long, vp, vp]
    # v10: hierarchy / streaming bridge, ODC pruning, structural choices
    lib.evo_aig_stamp.argtypes = [vp, vp, vp, vp, vp]
    lib.evo_aig_new_arena.restype = vp
    lib.evo_aig_new_arena.argtypes = [i32, C.c_long]
    lib.evo_aig_add_output.argtypes = [vp, i32]
    lib.evo_aig_and.restype = i32
    lib.evo_aig_and.argtypes = [vp, i32, i32]
    lib.evo_gen_csa.restype = vp
    lib.evo_gen_csa.argtypes = [i32, i32, i32, i32]
    lib.evo_aig_sig.argtypes = [vp, vp]
    lib.evo_odc.restype = vp
    lib.evo_odc.argtypes = [vp, vp]
    lib.evo_aig_import_exact.restype = vp
    lib.evo_aig_import_exact.argtypes = [i32, vp, vp, vp, i32, i32, vp]
    lib.evo_choice_build.restype = vp
    lib.evo_choice_build.argtypes = [i32, vp, vp, i32, C.c_long, i32, vp]
    lib.evo_choice_nmembers.restype = C.c_long
    lib.evo_choice_nmembers.argtypes = [vp]
    lib.evo_choice_members.argtypes = [vp, vp, vp, vp]
    lib.evo_choice_graph.restype = vp
    lib.evo_choice_graph.argtypes = [vp]
    lib.evo_choice_free.argtypes = [vp]
    lib.evo_map_choice.restype = vp
    lib.evo_map_choice.argtypes = [vp, vp, vp, i32, i32, i32, f64, f64, i32, vp, vp, vp, i32]
    # v9: packed-AIG memory probe, multilevel partition, STA and sizing
    lib.evo_partition_ml.restype = C.c_long
    lib.evo_partition_ml.argtypes = [vp, i32, f64, i32, vp, vp]
    lib.evo_aig_mem.restype = C.c_long
    lib.evo_aig_mem.argtypes = [vp, vp]
    lib.evo_tlib_new.restype = vp
    lib.evo_tlib_new.argtypes = [i32, vp, vp, vp, vp, vp, i32, vp, vp, vp, vp, vp, vp, vp, vp, vp, vp, vp, vp, vp, i32, vp, vp]
    lib.evo_tlib_free.argtypes = [vp]
    lib.evo_tnl_new.restype = vp
    lib.evo_tnl_new.argtypes = [i32, i32, vp, vp, vp, i32, vp, vp, vp, i32, vp, vp, i32, vp, vp, vp]
    lib.evo_tnl_free.argtypes = [vp]
    lib.evo_sta.restype = i32
    lib.evo_sta.argtypes = [vp, vp, vp, f64, f64, f64, f64, vp, vp]
    lib.evo_size.restype = i32
    lib.evo_size.argtypes = [vp, vp, vp, f64, f64, f64, f64, f64, i32, f64, i32, i32, vp]


def load():
    global _lib, _tried, _error
    with _lock:
        if _tried:
            return _lib
        _tried = True
        if os.environ.get("EVOHDL_NATIVE", "1") == "0":
            _error = "disabled by EVOHDL_NATIVE=0"
            return None
        cands: List[Path] = []
        if os.environ.get("EVOHDL_NATIVE_LIB"):
            cands.append(Path(os.environ["EVOHDL_NATIVE_LIB"]))
        cands.append(_NATIVE_DIR / "evohdl_native.so")
        for p in cands:
            if p.exists():
                try:
                    lib = C.CDLL(str(p))
                    _bind(lib)
                    _lib = lib
                    return _lib
                except OSError as e:
                    _error = str(e)
        so = _try_build()
        if so is not None:
            try:
                lib = C.CDLL(str(so))
                _bind(lib)
                _lib = lib
                return _lib
            except OSError as e:
                _error = str(e)
        _error = _error or "no prebuilt library and no C++ compiler"
        return None


def available() -> bool:
    return load() is not None


def last_error() -> str:
    return _error


def _ptr(a: np.ndarray):
    return a.ctypes.data_as(C.c_void_p)


# ---------------------------------------------------------------------------------------------- AIG transfer
class NativeAig:
    def __init__(self, handle, in_names, latch_names, out_names):
        self.h = handle
        self.in_names, self.latch_names, self.out_names = in_names, latch_names, out_names

    def __del__(self):
        try:
            if self.h and _lib:
                _lib.evo_aig_free(self.h)
        except Exception:
            pass

    def info(self) -> dict:
        a = np.zeros(6, dtype=np.int32)
        _lib.evo_aig_info(self.h, _ptr(a))
        return dict(size=int(a[0]), inputs=int(a[1]), latches=int(a[2]), ands=int(a[3]), outputs=int(a[4]), depth=int(a[5]))

    def derive(self, handle):
        return NativeAig(handle, self.in_names, self.latch_names, self.out_names)


def to_native(aig: Aig, in_order=None, latch_order=None, out_order=None) -> NativeAig:
    """Import a Python Aig. The optional *_order name lists reorder inputs/latches/outputs (used to align two designs for CEC)."""
    lib = load()
    if in_order is not None or latch_order is not None or out_order is not None:
        import copy
        aig = copy.copy(aig)
        if in_order is not None:
            d = dict(aig.inputs)
            aig.inputs = [(nm, d[nm]) for nm in in_order]
        if latch_order is not None:
            d = {l["name"]: l for l in aig.latches}
            aig.latches = [d[nm] for nm in latch_order]
        if out_order is not None:
            d = dict(aig.outputs)
            aig.outputs = [(nm, d[nm]) for nm in out_order]
    n = aig.size
    kind = np.fromiter((_CH_KIND[k] for k in aig.kind), dtype=np.uint8, count=n)
    f0 = np.asarray(aig.f0, dtype=np.int32)
    f1 = np.asarray(aig.f1, dtype=np.int32)
    in_vars = np.asarray([lit >> 1 for _, lit in aig.inputs], dtype=np.int32)
    lv = np.asarray([l["q"] >> 1 for l in aig.latches], dtype=np.int32)
    li = np.asarray([l["init"] for l in aig.latches], dtype=np.int32)
    ln = np.asarray([(-1 if l["next"] is None else l["next"]) for l in aig.latches], dtype=np.int32)
    outs = np.asarray([lit for _, lit in aig.outputs], dtype=np.int32)

    _validate_arrays(kind, f0, f1, outs, len(in_vars))

    def p(a):
        return _ptr(a) if a.size else None

    h = lib.evo_aig_import(n, p(kind), p(f0), p(f1), len(in_vars), p(in_vars), len(lv), p(lv), p(li), p(ln), len(outs), p(outs))
    return NativeAig(h, [nm for nm, _ in aig.inputs], [l["name"] for l in aig.latches], [nm for nm, _ in aig.outputs])


def _validate_arrays(kind, f0, f1, outs, ni):
    """Reject malformed graphs before they reach C++ (a literal pointing past its node would corrupt the heap)."""
    n = len(kind)
    ids = np.arange(n)
    a = kind == 3
    if np.any((f0[a] >> 1) >= ids[a]) or np.any((f1[a] >> 1) >= ids[a]) or (len(outs) and np.any((outs >> 1) >= n)):
        raise ValueError("malformed AIG: literal references a node that does not precede it")


def to_native_exact(aig: Aig) -> NativeAig:
    """1:1 import for choice networks: every node keeps its id (dangling choice members are NOT dropped, nothing is re-strashed)."""
    if aig.latches:
        raise Unsupported("choice networks are combinational")
    lib = load()
    n = aig.size
    kind = np.fromiter((_CH_KIND[k] for k in aig.kind), dtype=np.uint8, count=n)
    f0, f1 = np.asarray(aig.f0, dtype=np.int32), np.asarray(aig.f1, dtype=np.int32)
    outs = np.asarray([lit for _, lit in aig.outputs], dtype=np.int32)
    _validate_arrays(kind, f0, f1, outs, len(aig.inputs))
    p = lambda a: _ptr(a) if a.size else None
    h = lib.evo_aig_import_exact(n, p(kind), p(f0), p(f1), len(aig.inputs), len(outs), p(outs))
    return NativeAig(h, [nm for nm, _ in aig.inputs], [], [nm for nm, _ in aig.outputs])


def build_choice_network(variants, nsim: int = 512, seed: int = 5, max_members_per_class: int = 4, max_cone=None, conflict_limit: int = 3000):
    """C++ structural choice-network builder (same contract as choices.build_choice_network_py): returns (Aig, members, stats).
    No node cap. max_cone bounds the SAT cone of one proof (None: unlimited up to 20k nodes in the merged graph, else 4000); an
    oversized proof is UNKNOWN = not merged. Simulation patterns are the reference's Mersenne-Twister stream (bit-identical classes)."""
    import random
    lib = load()
    first = variants[0]
    if any(v.latches for v in variants):
        raise ValueError("choice networks are built for combinational designs only")
    in_order = [nm for nm, _ in first.inputs]
    out_order = [nm for nm, _ in first.outputs]
    nats = [to_native(v, in_order=in_order, out_order=out_order) for v in variants]
    total = sum(x.info()["size"] for x in nats)
    rng = random.Random(seed)
    words = nsim // 64
    if nsim != 512:
        raise ValueError("the native builder simulates 512 patterns")
    pats = np.zeros(len(in_order) * words, dtype=np.uint64)
    for i, _nm in enumerate(in_order):
        x = rng.getrandbits(nsim)
        for w in range(words):
            pats[i * words + w] = (x >> (64 * w)) & 0xFFFFFFFFFFFFFFFF
    if max_cone is None:
        max_cone = (1 << 30) if total <= 20000 else 4000
    hs = (C.c_void_p * len(nats))(*[x.h for x in nats])
    st = np.zeros(5, dtype=np.int64)
    ch = lib.evo_choice_build(len(nats), C.cast(hs, C.c_void_p), _ptr(pats), max_members_per_class, conflict_limit, max_cone, _ptr(st))
    nm = int(lib.evo_choice_nmembers(ch))
    rep = np.zeros(max(1, nm), dtype=np.int32); mem = np.zeros(max(1, nm), dtype=np.int32); ph = np.zeros(max(1, nm), dtype=np.int32)
    lib.evo_choice_members(ch, _ptr(rep), _ptr(mem), _ptr(ph))
    gh = lib.evo_choice_graph(ch)
    lib.evo_choice_free(ch)
    g = from_native(NativeAig(gh, in_order, [], out_order))
    members = {}
    for r, m, p_ in zip(rep[:nm].tolist(), mem[:nm].tolist(), ph[:nm].tolist()):
        members.setdefault(r, []).append((m, p_))
    stats = {"sat_calls": int(st[0]), "conflicts": 0, "merged": int(st[1]), "unknown": int(st[2]), "members": int(st[3]), "nodes_in": int(st[4]),
             "engine": "native"}
    return g, members, stats


def export_arrays(nat: NativeAig):
    info = nat.info()
    n = info["size"]
    kind = np.zeros(n, dtype=np.uint8)
    f0 = np.zeros(n, dtype=np.int32)
    f1 = np.zeros(n, dtype=np.int32)
    outs = np.zeros(max(1, info["outputs"]), dtype=np.int32)
    nexts = np.zeros(max(1, info["latches"]), dtype=np.int32)
    linit = np.zeros(max(1, info["latches"]), dtype=np.int32)
    _lib.evo_aig_export(nat.h, _ptr(kind), _ptr(f0), _ptr(f1), _ptr(outs), _ptr(nexts), _ptr(linit))
    return info, kind, f0, f1, outs[: info["outputs"]], nexts[: info["latches"]], linit[: info["latches"]]


def from_native(nat: NativeAig) -> Aig:
    info, kind, f0, f1, outs, nexts, linit = export_arrays(nat)
    g = Aig()
    n = info["size"]
    g.kind = [_KIND_CH[k] for k in kind.tolist()]
    g.f0 = f0.tolist()
    g.f1 = f1.tolist()
    g._skey = [None] * n
    for v in range(1 + info["inputs"] + info["latches"], n):
        key = (g.f0[v], g.f1[v])
        g._skey[v] = key
        g.strash[key] = v * 2
    g.inputs = [(nm, (1 + i) * 2) for i, nm in enumerate(nat.in_names)]
    g.latches = [{"name": nm, "q": (1 + info["inputs"] + j) * 2, "next": (None if nexts[j] < 0 else int(nexts[j])), "init": int(linit[j])}
                 for j, nm in enumerate(nat.latch_names)]
    g.outputs = [(nm, int(outs[i])) for i, nm in enumerate(nat.out_names)]
    return g


def optimize(aig: Aig, effort: int = 2, rounds: int = 3, min_gain: float = 0.003) -> Aig:
    nat = to_native(aig)
    res = nat.derive(load().evo_optimize(nat.h, effort, rounds, float(min_gain)))
    return from_native(res)


def run_pass(aig: Aig, name: str, **kw) -> Aig:
    """One native pass: balance | rewrite | refactor | resub | fraig (used by the parity tests)."""
    lib = load()
    nat = to_native(aig)
    if name == "balance":
        h = lib.evo_balance(nat.h)
    elif name == "rewrite":
        h = lib.evo_rewrite(nat.h, 4, 8, 1, int(kw.get("zero_gain", False)))
    elif name == "refactor":
        h = lib.evo_rewrite(nat.h, 6, 5, 0, int(kw.get("zero_gain", False)))
    elif name == "resub":
        h = lib.evo_resub(nat.h)
    elif name == "fraig":
        h = lib.evo_fraig(nat.h)
    elif name == "odc":
        st = np.zeros(3, dtype=np.int64)
        h = lib.evo_odc(nat.h, _ptr(st))
        run_pass.last_odc_stats = {"windows": int(st[0]), "replaced": int(st[1]), "saved": int(st[2])}
    else:
        raise ValueError(name)
    return from_native(nat.derive(h))


# ---------------------------------------------------------------------------------------------- mapper
_MAPLIBS: Dict[tuple, "NativeMapLib"] = {}


class NativeMapLib:
    def __init__(self, tm, power_aware=False):
        lib = tm.lib
        self.cells = lib.combinational_cells()
        self.cidx = {c.name: i for i, c in enumerate(self.cells)}
        area = np.asarray([c.area for c in self.cells], dtype=np.float64)
        delay = np.asarray([tm._delay[c.name] for c in self.cells], dtype=np.float64)
        groups: Dict[tuple, list] = {}
        for cell in self.cells:                                   # same grouping / pick rules as TechMapper._build_matches
            pins = cell.input_pins
            n = len(pins)
            if n < 2 or n > tm.k or len(cell.output_pins) != 1:
                continue
            groups.setdefault((n, cell.truth_table(pins)), []).append(cell)
        gn, gf, gnp, gp = [], [], [], []
        for (n, f), cs in groups.items():
            picks = {min(cs, key=lambda c: (c.area, c.name)).name, min(cs, key=lambda c: (tm._delay[c.name], c.area, c.name)).name}
            if power_aware:
                def input_cap(cell):
                    return sum(cell.pins[pin].capacitance for pin in cell.input_pins)

                picks.add(min(cs, key=lambda c: (input_cap(c), c.area, c.leakage, c.name)).name)
            gn.append(n)
            gf.append(f)
            gnp.append(len(picks))
            gp += [self.cidx[nm] for nm in sorted(picks)]
        gn, gf = np.asarray(gn, dtype=np.int32), np.asarray(gf, dtype=np.uint64)
        gnp, gp = np.asarray(gnp, dtype=np.int32), np.asarray(gp, dtype=np.int32)
        self.k = tm.k
        self.inv = self.cidx[tm.inv.name]
        self.h = load().evo_maplib_new(len(self.cells), _ptr(area), _ptr(delay), self.inv, tm.k, len(gn), _ptr(gn), _ptr(gf), _ptr(gnp), _ptr(gp))
        if power_aware and hasattr(load(), "evo_maplib_enable_power_priority"):
            load().evo_maplib_enable_power_priority.argtypes = [C.c_void_p]
            load().evo_maplib_enable_power_priority.restype = None
            load().evo_maplib_enable_power_priority(self.h)
        self.delay = delay

    def __del__(self):
        try:
            if self.h and _lib:
                _lib.evo_maplib_free(self.h)
        except Exception:
            pass


def _maplib_key(tm, power_aware=False) -> tuple:
    """Content key of a mapping library. It MUST cover everything NativeMapLib bakes in: the cell set, the areas (they decide the
    per-function-group `picks`), the nominal delays, K and the inverter. (v8 keyed on names only, so a jittered-area copy of the
    library silently reused the picks of whichever library was built first -> the result depended on call history, which differed
    between jobs=1 and the fork pool: the 'chaotic remap' non-determinism.)"""
    import hashlib
    cells = tm.lib.combinational_cells()
    h = hashlib.blake2b(digest_size=16)
    for c in cells:
        h.update(f"{c.name}|{c.area!r}|{tm._delay[c.name]!r};".encode())
        if power_aware:
            caps = tuple(c.pins[pin].capacitance for pin in c.input_pins)
            h.update(f"{caps!r}|{c.leakage!r};".encode())
    return (tm.lib.name, h.hexdigest(), tm.k, tm.inv.name, power_aware)


_MAPLIB_LRU = 24          # bounded: every jittered library is a different key


def _maplib_for(tm, *, power_aware=False) -> NativeMapLib:
    key = _maplib_key(tm, power_aware)
    ml = _MAPLIBS.pop(key, None)
    if ml is None:
        ml = NativeMapLib(tm, power_aware)
        while len(_MAPLIBS) >= _MAPLIB_LRU:
            _MAPLIBS.pop(next(iter(_MAPLIBS)))      # dict preserves insertion order -> oldest first (deterministic eviction)
    _MAPLIBS[key] = ml                              # (re)insert as most recently used
    return ml


def map_netlist(tm, aig: Aig, name: str, clock: str, members=None, *, cryo_power=None) -> Netlist:
    """Native replacement of TechMapper.map; with `members` (structural choices) the class-aware C++ mapper is used."""
    lib = load()
    ml = NativeMapLib(tm, power_aware=True) if cryo_power is not None else _maplib_for(tm)
    nat = to_native_exact(aig) if members else to_native(aig)
    areas = np.asarray([tm.lib.cells[c.name].area for c in ml.cells], dtype=np.float64)     # honours jittered libraries
    slack, target = float(getattr(tm, "delay_slack", 0.0)), float(getattr(tm, "delay_target", 0.0))
    pk = int(getattr(tm, "pareto_k", 0)) if tm.objective == "delay" else 0
    if cryo_power is not None:
        from evohdl.eda.cryo import power_cover
        res = power_cover(lib, nat, ml, tm, areas, cryo_power)
    elif members:
        trip = [(r, m, p_) for r, lst in members.items() for m, p_ in lst]
        mr = np.asarray([t[0] for t in trip], dtype=np.int32); mm = np.asarray([t[1] for t in trip], dtype=np.int32)
        mp_ = np.asarray([t[2] for t in trip], dtype=np.int32)
        res = lib.evo_map_choice(ml.h, nat.h, _ptr(areas), 1 if tm.objective == "delay" else 0, tm.max_cuts, tm.recovery_passes, slack, target,
                                 len(trip), _ptr(mr), _ptr(mm), _ptr(mp_), pk)
        if tm.objective == "delay":
            dd = np.zeros(2); lib.evo_map_delays(res, _ptr(dd)); tm.last_delays = (float(dd[0]), float(dd[1]))
    elif tm.objective == "delay" and (slack or target or pk):
        res = lib.evo_map_ex(ml.h, nat.h, _ptr(areas), 1, tm.max_cuts, tm.recovery_passes, slack, target, pk)
        dd = np.zeros(2); lib.evo_map_delays(res, _ptr(dd)); tm.last_delays = (float(dd[0]), float(dd[1]))
    else:
        res = lib.evo_map(ml.h, nat.h, _ptr(areas), 1 if tm.objective == "delay" else 0, tm.max_cuts, tm.recovery_passes)
        if tm.objective == "delay":
            dd = np.zeros(2)
            lib.evo_map_delays(res, _ptr(dd)); tm.last_delays = (float(dd[0]), float(dd[1]))
    bad = C.c_int(0)
    status = lib.evo_map_status(res, C.byref(bad))
    if status == 3:
        lib.evo_map_free(res)
        raise ValueError("combinational cycle in the representative network")
    if status != 0:
        lib.evo_map_free(res)
        raise ValueError(f"no library match for node {bad.value} (library too small?)")
    info, kind_a, f0, f1, outs, nexts, linit = export_arrays(nat)
    n2 = 2 * info["size"]
    ck = np.zeros(n2, dtype=np.int8)
    cnf = np.zeros(n2, dtype=np.int8)
    ccell = np.zeros(n2, dtype=np.int32)
    cfin = np.zeros(n2 * 6, dtype=np.int32)
    lib.evo_map_export(res, _ptr(ck), _ptr(cnf), _ptr(ccell), _ptr(cfin))
    lib.evo_map_free(res)
    ck, cnf, ccell, cfin = ck.tolist(), cnf.tolist(), ccell.tolist(), cfin.tolist()

    nl = Netlist(name)
    nl.inputs = list(nat.in_names)
    nl.outputs = list(nat.out_names)
    net_of: Dict[int, str] = {}
    for i, nm in enumerate(nat.in_names):
        net_of[(1 + i) * 2] = nm
    for j, nm in enumerate(nat.latch_names):
        net_of[(1 + info["inputs"] + j) * 2] = nm
    inv_name, inv_in, inv_out = tm.inv.name, tm.inv_in, tm.inv_out
    cells = ml.cells

    def realize(root: int) -> str:
        stack = [root]
        while stack:
            key = stack[-1]
            if key in net_of:
                stack.pop()
                continue
            v, ph = key >> 1, key & 1
            if v == 0:
                net_of[key] = CONST1 if ph else CONST0
                stack.pop()
                continue
            kd = ck[key]
            if kd in (CK_INV, CK_LEAF):
                deps = [(v << 1) | (1 - ph)]
            elif kd == CK_WIRE:
                deps = [cfin[key * 6]]
            elif kd == CK_CONST:
                deps = []
            else:
                deps = cfin[key * 6: key * 6 + cnf[key]]
            pending = [d for d in deps if d not in net_of]
            if pending:
                stack.extend(pending)
                continue
            stack.pop()
            if kd in (CK_INV, CK_LEAF):
                out = nl.fresh_net()
                nl.add_cell(inv_name, {inv_in: net_of[deps[0]], inv_out: out})
            elif kd == CK_WIRE:
                out = net_of[deps[0]]
            elif kd == CK_CONST:
                out = CONST1 if ccell[key] else CONST0
            else:
                cell = cells[ccell[key]]
                pins = cell.input_pins
                conns = {pins[j]: net_of[deps[j]] for j in range(len(pins))}
                out = nl.fresh_net()
                conns[cell.output_pins[0]] = out
                nl.add_cell(cell.name, conns)
            net_of[key] = out
        return net_of[root]

    for i, oname in enumerate(nat.out_names):
        lit = int(outs[i])
        nl.aliases[oname] = realize((lit >> 1) * 2 + (lit & 1))
    ffs = tm.lib.ff_cells()
    if nat.latch_names:
        if not ffs:
            raise ValueError("design has registers but the library has no flip-flop cell")
        plain = [f for f in ffs if sorted(f.input_pins) == ["CLK", "D"] and f.output_pins == ["Q"]] or ffs
        ff = min(plain, key=lambda f: (f.area, f.name))
        nl.clock = clock
        if clock not in nl.inputs:
            nl.inputs.append(clock)
        for j, lname in enumerate(nat.latch_names):
            nxt = int(nexts[j])
            if nxt < 0:
                raise ValueError(f"register {lname} has no next-state function")
            d = realize((nxt >> 1) * 2 + (nxt & 1))
            nl.add_cell(ff.name, {"D": d, "CLK": clock, "Q": lname})
    return nl


# ---------------------------------------------------------------------------------------------- equivalence checking
def equiv(a: Aig, b: Aig, conflict_limit: int = 200000):
    """Matched-state combinational CEC in C++ (SAT sweeping miter + final proofs). Latch outputs are free variables and
    next-state functions are compared like outputs. Returns (status, counterexample dict, stats) with status in
    EQUIVALENT | NOT_EQUIVALENT | UNKNOWN. The caller must have checked that names / latch inits match."""
    lib = load()
    ins = [n for n, _ in a.inputs]
    lat = [l["name"] for l in a.latches]
    outs = [n for n, _ in a.outputs]
    na = to_native(a, ins, lat, outs)
    nb = to_native(b, ins, lat, outs)
    cex = np.zeros(max(1, len(ins) + len(lat)), dtype=np.int32)
    stats = np.zeros(2, dtype=np.int64)
    r = lib.evo_cec(na.h, nb.h, int(conflict_limit), _ptr(cex), _ptr(stats))
    st = {"sweep_checks": int(stats[0]), "sat_calls": int(stats[1])}
    if r == 1:
        return "EQUIVALENT", {}, st
    if r == 0:
        names = ins + lat
        return "NOT_EQUIVALENT", {nm: int(cex[i]) for i, nm in enumerate(names)}, st
    return "UNKNOWN", {}, st


# ---------------------------------------------------------------------------------------------- netlist helpers
class Unsupported(Exception):
    pass


_TT_CACHE: Dict[tuple, tuple] = {}


def _cell_tt(lib, ctype):
    # keyed by library name + cell name + the cell's own function signature (never by object address: ids are reused after GC,
    # and two libraries may share a cell name)
    lc0 = lib.cells[ctype]
    key = (lib.name, ctype, tuple(lc0.input_pins), tuple(lc0.output_pins), bool(lc0.is_ff))
    r = _TT_CACHE.get(key)
    if r is None:
        lc = lib.cells[ctype]
        if lc.is_ff:
            _TT_CACHE[key] = (0, 0, True)
            return _TT_CACHE[key]
        pins = lc.input_pins
        if len(pins) > 6 or len(lc.output_pins) != 1:
            raise Unsupported(f"cell {ctype}: {len(pins)} inputs / {len(lc.output_pins)} outputs")
        r = _TT_CACHE[key] = (lc.truth_table(pins), len(pins), lc.is_ff)
    return r


def flatten(nl, lib):
    """Netlist -> integer arrays for the kernel (net 0/1 = constants)."""
    ids = {CONST0: 0, CONST1: 1}
    names = [CONST0, CONST1]

    def nid(n):
        i = ids.get(n)
        if i is None:
            i = ids[n] = len(names)
            names.append(n)
        return i

    in_ids = [nid(n) for n in nl.inputs]
    tts, ms, ins, outs = [], [], [], []
    ffq, ffd, driven = [], [], set(in_ids)
    res = nl.resolve
    for c in nl.cells:
        tt, m, is_ff = _cell_tt(lib, c.type)
        if is_ff:
            q = nid(c.pins["Q"])
            ffq.append(q)
            ffd.append(nid(res(c.pins["D"])))
            driven.add(q)
            continue
        lc = lib.cells[c.type]
        row = [nid(res(c.pins[p])) for p in lc.input_pins]
        o = nid(c.pins[lc.output_pins[0]])
        tts.append(tt)
        ms.append(m)
        ins.extend(row + [0] * (6 - m))
        outs.append(o)
        driven.add(o)
    out_ids = [nid(res(nl.aliases.get(o, o))) for o in nl.outputs]
    arr = dict(
        tt=np.asarray(tts, dtype=np.uint64), m=np.asarray(ms, dtype=np.int32), inn=np.asarray(ins, dtype=np.int32),
        out=np.asarray(outs, dtype=np.int32), in_ids=np.asarray(in_ids, dtype=np.int32), ffq=np.asarray(ffq, dtype=np.int32),
        ffd=np.asarray(ffd, dtype=np.int32), out_ids=np.asarray(out_ids, dtype=np.int32))
    return names, arr, driven


def _flat_args(names, a):
    def p(x):
        return _ptr(x) if x.size else None
    return (len(names), len(a["m"]), p(a["tt"]), p(a["m"]), p(a["inn"]), p(a["out"]), len(a["in_ids"]), p(a["in_ids"]),
            len(a["ffq"]), p(a["ffq"]), p(a["ffd"]), len(a["out_ids"]), p(a["out_ids"]))


def netlist_to_aig(nl, lib) -> Aig:
    names, a, _ = flatten(nl, lib)
    h = load().evo_nl_to_aig(*_flat_args(names, a))
    if not h:
        raise ValueError("combinational loop or undriven net in the netlist")
    qn = [names[i] for i in a["ffq"].tolist()]
    return from_native(NativeAig(h, list(nl.inputs), qn, list(nl.outputs)))


def netlist_toggles(nl, lib, vecs, nbits):
    """vecs: list (per cycle) of lists of input words (order of nl.inputs). -> {net: toggle count} for every driven net."""
    names, a, driven = flatten(nl, lib)
    cyc = len(vecs)
    v = np.asarray(vecs, dtype=np.uint64).reshape(cyc, max(1, len(nl.inputs)))
    tog = np.zeros(len(names), dtype=np.int64)
    r = load().evo_nl_toggles(*_flat_args(names, a), cyc, nbits, _ptr(v), _ptr(tog))
    if r != 0:
        raise ValueError("combinational loop in the netlist")
    return {names[i]: int(tog[i]) for i in sorted(driven) if i >= 2}
