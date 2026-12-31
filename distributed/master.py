"""Distributed master for tile synthesis, hierarchical ILM timing and compositional LEC.

Workers stream records into a disk-backed store. Region closure maps one boundary CSR
shard at a time and propagates top-level L2 budgets into the regional L1 analyses.
Expired leases are requeued so another worker can complete the tile.

    python -m distributed.master --design designs.json --workers 4          # local cluster simulator: spawns 4 worker processes
    python -m distributed.master --design designs.json --master-bind 0.0.0.0:9000 --workers 0

design spec (JSON):  {"name": "soc", "partitions": [
    {"name": "mac16", "kind": "mac", "w": 16, "rows_per_stage": 4, "target_ands": 80000000},
    {"name": "ctrl",  "kind": "irregular", "ands": 30000, "seed": 7, "ni": 128, "nout": 64, "count": 2500}]}
A partition is ONE unique module (one task) instantiated `count` times (or enough times to reach `target_ands`) in a chain; partitions are independent chains.

Hierarchical Macro-Tile mode:

    python -m distributed.master --gates 1000000000 --workers 4                 # 1 B-AND hierarchical SoC: members -> Macro-Tiles (200k-500k ANDs) -> dedup -> ILM STA -> cut-point LEC
    python -m distributed.master --gates 5000000 --irregular --workers 4        # zero-dedup irregular design: every tile has its own seeded random topology

The design spec has "members" (generators), "blocks" (pattern and repeat) and an
optional "region_tiles" width. Generated SoCs use 32 Macro-Tiles per region.
"""
from __future__ import annotations

import argparse
import heapq
import json
import math
import mmap
import os
import re
import secrets
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from contextlib import closing
from pathlib import Path
from typing import Callable, Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from distributed.protocol import Connection, ProtocolError, listen, pack_generator, recv_blob, recv_header, send_msg  # noqa: E402

CERT_FMT = "<32s32s32s32s32siiqqQd"
TRANSPORT = "TCP HMAC-SHA256, POD task descriptors and mmap record buffers"


def parse_certificate(blob: bytes) -> dict:
    spec, impl, lib, key, digest, verdict, _pad, checks, calls, climit, secs = struct.unpack_from(CERT_FMT, blob)
    return {"spec_sha256": spec.hex(), "impl_sha256": impl.hex(), "library_sha256": lib.hex(), "key_sha256": key.hex(), "digest_sha256": digest.hex(),
            "verdict": {1: "EQUIVALENT", 0: "NOT_EQUIVALENT"}.get(verdict, "UNKNOWN"), "sat_checks": checks, "sat_calls": calls, "conflict_limit": climit, "seconds": secs}


class Master:
    def __init__(self, design: dict, store_path: str, params: Optional[dict] = None, lib_path: Optional[str] = None, lease_s: float = 900.0, max_attempts: int = 3,
                 host: str = "127.0.0.1", port: int = 0, authkey: Optional[bytes] = None, progress: Optional[Callable[[dict], None]] = None,
                 shared_dir=None, worker_cache=None, s3_sync=None, keep_mapped=True):
        self.design, self.store_path, self.params = design, os.path.abspath(store_path), dict(params or {})
        self.greedy_polish = self.params.pop("greedy_polish", True)
        self.lib_path = os.path.abspath(lib_path or os.path.join(ROOT, "libs", "sky130_hd_usable.lib"))
        self.lease_s, self.max_attempts, self.progress = lease_s, max_attempts, progress
        self.authkey = authkey or secrets.token_bytes(16)
        self.shared_dir, self.worker_cache, self.s3_sync = shared_dir, worker_cache, s3_sync
        self.keep_mapped = keep_mapped
        self.lock = threading.Lock(); self.cv = threading.Condition(self.lock)
        self.tasks: List[dict] = []
        self.soc = None
        self.region_tiles = int(design.get("region_tiles", 0))
        if not 0 <= self.region_tiles <= 32:
            raise ValueError("region_tiles must be in 1..32, or 0 for legacy flat closure")
        if "members" in design:
            self._init_soc(design)
        else:
            parts = design["partitions"]
            # Module DAG: one leaf task per unique tile, one "finish" node depending on all of them
            self.dag = {"finish": [f"tile:{p.get('name', i)}" for i, p in enumerate(parts)]}
            for i, p in enumerate(parts):
                gen = {k: v for k, v in p.items() if k not in ("count", "target_ands", "name")}
                self.tasks.append({"id": i, "name": p.get("name", f"p{i}"), "gen": gen, "state": "pending", "attempts": 0, "deadline": 0.0, "worker": None, "meta": None})
        self.pending = deque(range(len(self.tasks)))
        self.leases = []
        self.done = 0; self.retries = 0; self.bytes_in = 0; self.stop = False
        self.store = None; self.cert_digests: Dict[int, dict] = {}; self.worker_peaks: Dict[str, float] = {}; self.connected = set()
        self.threads: List[threading.Thread] = []
        self.clients = set()
        self.inflight_acks = 0
        self.fault_pulls = {}
        self.listener = listen(host, port, self.authkey); self.address = self.listener.address

    # ---------------------------------------------------------------- v14: macro-tile mode
    def _init_soc(self, design: dict):
        """Flatten the SoC, cluster it into Macro-Tiles, create one worker task per UNIQUE member (canonical-key dedup)."""
        from distributed import macro as mc
        from evohdl.eda import native_hier as nh
        from evohdl.eda.liberty import load_liberty
        self.hl = nh.HierLib(load_liberty(self.lib_path))
        lib_hash = bytes(self.hl.lib_hash.tobytes())
        cfg = design.get("macro", {})
        names = list(design["members"])
        sizes = design.get("sizes") or {n: int(design["members"][n].get("ands", 0)) for n in names}
        t0 = time.time()
        st = mc.SocStream(design, sizes, lib_hash)
        g = mc.group_macros(st, lo=int(cfg.get("min", 200_000)), target=int(cfg.get("target", 300_000)), hi=int(cfg.get("max", 500_000)),
                            disk_catalog=bool(self.region_tiles))
        self.soc = {"stream": st, "groups": g, "group_seconds": time.time() - t0, "cfg": cfg}
        used = sorted(set(g.type_member))                         # module-table indices that occur in some macro type
        by_key: Dict[bytes, int] = {}; self.mod_task: Dict[int, int] = {}
        for mi in used:
            k = st.key[mi]
            if k not in by_key:
                tid = len(self.tasks); by_key[k] = tid
                self.tasks.append({"id": tid, "name": st.names[mi], "gen": dict(st.gens[mi]), "state": "pending", "attempts": 0, "deadline": 0.0, "worker": None, "meta": None})
            self.mod_task[mi] = by_key[k]
        self.dag = {"finish": [f"macro:{t}" for t in range(g.unique_types)]}
        for t in range(g.unique_types):
            self.dag[f"macro:{t}"] = sorted({f"tile:{self.tasks[self.mod_task[m]]['name']}" for m in g.members_of(t)})

    def _finish_soc(self, workers: int, t_start: float, t_tiles: float) -> dict:
        from distributed import macro as mc
        from evohdl.eda import native_hier as nh
        hl, st, g = self.hl, self.soc["stream"], self.soc["groups"]
        irregular = bool(self.design.get("irregular"))
        mem = {}
        for mi, tid in self.mod_task.items():
            t = self.tasks[tid]; m = t["meta"]; r = m["result"]; cd = self.cert_digests.get(tid)
            mem[mi] = {"task": tid, "id": int(m["id"], 16), "ni": m["ports"][0], "no": m["ports"][1], "lec": r["lec"],
                       "digest": bytes.fromhex(cd["digest_sha256"]) if cd else bytes(32), "res": r}
        # ---- one macro record per unique spec-level type (composition happens ONCE per type)
        types, t_compose = [], time.time()
        with nh.TileStoreW(self.store_path, create=False) as store:
            for t in range(g.unique_types):
                info = [mem[m] for m in g.members_of(t)]
                if len(info) == 1:
                    leaf = info[0]
                    mid, lec_t, cert, comp = leaf["id"], leaf["lec"], self.cert_digests.get(leaf["task"]), None
                else:
                    comp = nh.compose_macro(hl, store, [i["id"] for i in info], [i["lec"] for i in info], [i["digest"] for i in info])
                    cert = parse_certificate(comp["cert"]); mid = comp["id"]; lec_t = int(comp["miter_verdict"])
                    if cert["verdict"] != "EQUIVALENT" and lec_t == 1:
                        lec_t = 2
                tot = {"and_nodes": 0, "cells": 0, "area_um2": 0.0, "dyn_uw": 0.0, "leak_uw": 0.0, "ilm_cells": 0}
                for i in info:
                    r = i["res"]; tot["and_nodes"] += r["ands_spec"]; tot["cells"] += r["cells"] + r["ffs"]; tot["area_um2"] += r["area_um2"]
                    tot["dyn_uw"] += r["dyn_uw"]; tot["leak_uw"] += r["leak_uw"]; tot["ilm_cells"] += r["ilm_cells"] + r["ilm_ffs"]
                types.append({"type": t, "macro_id": mid, "members": len(info), "ni": int(g.type_ni[t]), "no": int(g.type_no[t]), "placements": int(g.type_count[t]), "spec_key": g.type_key[t].hex()[:16],
                              "lec": lec_t, "cert": cert, "composed": comp, "tot": tot, "ands_measured": int(g.type_ands[t])})
        t_compose = time.time() - t_compose
        # ---- structural dedup: macro types with the same native macro id are ONE unique tile
        uid_of: Dict[int, int] = {}
        for ty in types:
            uid_of.setdefault(ty["macro_id"], len(uid_of))
        import numpy as np
        t2id = np.asarray([ty["macro_id"] for ty in types], dtype=np.uint64)
        pl = np.frombuffer(g.pl_type, dtype=np.uint32)
        ids = t2id[pl]; ni = np.asarray([ty["ni"] for ty in types], dtype=np.int32)[pl]; no = np.asarray([ty["no"] for ty in types], dtype=np.int32)[pl]
        ulec, digests = {}, {}
        for ty in types:
            mid = ty["macro_id"]
            old, new = ulec.get(mid, 1), ty["lec"]
            ulec[mid] = 0 if 0 in (old, new) else max(old, new)
            digests[mid] = bytes.fromhex(ty["cert"]["digest_sha256"]) if ty["cert"] else bytes(32)
        uids = list(uid_of); ulecs = [ulec[u] for u in uids]
        self.store = None
        t1 = time.time()
        params = dict(self.params); params.setdefault("global_size", 1)
        if self.region_tiles:
            with tempfile.TemporaryDirectory(prefix="boundary-", dir=os.path.dirname(self.store_path)) as catalog_dir:
                catalog = os.path.join(catalog_dir, "csr.evt")
                mc.write_boundary_catalog(catalog, ni, no, self.region_tiles)
                fin = nh.finish_regions(hl, params, self.store_path, catalog, self.region_tiles, ids, ni, no, uids, ulecs,
                                        [digests[u] for u in uids])
        else:
            fin = nh.finish_seq(hl, params, self.store_path, ids, ni, no, uids, ulecs)
        t_fin = time.time() - t1
        _, peak = nh.rss_mb()
        total_tiles, unique_tiles = int(g.placements), len(uid_of)
        tot = {"and_nodes": 0, "mapped_cells": 0, "area_um2": 0.0, "dyn_uw": 0.0, "leak_uw": 0.0, "ilm_cells": 0, "full_cells": 0}
        for ty in types:
            c = ty["placements"]; x = ty["tot"]
            tot["and_nodes"] += c * x["and_nodes"]; tot["mapped_cells"] += c * x["cells"]; tot["area_um2"] += c * x["area_um2"]; tot["dyn_uw"] += c * x["dyn_uw"]; tot["leak_uw"] += c * x["leak_uw"]
            tot["ilm_cells"] += c * x["ilm_cells"]; tot["full_cells"] += c * x["cells"]
        tile_rows = []
        for tid in range(len(self.tasks)):
            t = self.tasks[tid]; m = t["meta"]; r = m["result"]
            tile_rows.append({"task": tid, "name": t["name"], "gen": t["gen"], "native_id": m["id"], "ands": r["ands_spec"], "cells": r["cells"] + r["ffs"], "area_um2": r["area_um2"],
                              "delay_ns": r["min_period_ns"], "wns_ns": r["wns_ns"], "power_mw": (r["dyn_uw"] + r["leak_uw"]) * 1e-3, "lec": {1: "EQUIVALENT", 0: "NOT_EQUIVALENT"}.get(r["lec"], "UNKNOWN"),
                              "ilm_reduction_pct": r["ilm_reduction_pct"], "tile_rss_peak_mb": r.get("rss_peak_mb"),
                              "area_recovery_swaps": r.get("area_recovery_swaps", 0),
                              "worker": m["worker"], "worker_seconds": m["seconds"], "attempts": t["attempts"]})
        leaf_ok = all(mm["lec"] == 1 for mm in mem.values())
        macro_ok = all(ty["lec"] == 1 for ty in types)
        lec_ok = leaf_ok and macro_ok and fin["miter_verdict"] == 1
        member_ids = {m["id"] for m in mem.values()}
        soc = {"name": self.design.get("name"), "instances": int(st.instances), "unique_members": len(member_ids), "unique_member_specs": len(self.tasks), "total_tiles": total_tiles, "unique_tiles": unique_tiles,
               "unique_tile_specs": g.unique_types, "dedup_ratio": total_tiles / max(unique_tiles, 1), "dedup_hit_rate": 1.0 - unique_tiles / max(total_tiles, 1),
               "tile_ands_min": min(int(x) for x in g.type_ands), "tile_ands_max": max(int(x) for x in g.type_ands), "tile_ands_avg": tot["and_nodes"] / max(total_tiles, 1),
               "undersized_types": g.undersized, "oversized_types": g.oversized, "group_seconds": self.soc["group_seconds"], "compose_seconds": t_compose,
               "master_buffer_bytes": g.buffer_bytes() + len(st.inst_mod) * 5 + len(st.ni) * 20, "boundary_nets": int(ni.sum()) + int(no.sum()), "irregular": irregular,
               "wiring_rule": "input p of instance j <- output (p mod no_{j-1}) of instance j-1", "global_net_id": "(uint64(tile_id) << 32) | local_id"}
        if irregular and unique_tiles != total_tiles:
            raise RuntimeError(f"irregular benchmark is not zero-dedup: {unique_tiles} unique of {total_tiles} tiles")
        tiers = {}
        if self.region_tiles:
            soc.update(regions=fin["instances"], unique_regions=fin["unique_modules"], region_tiles=self.region_tiles)
            tot.update(l1_cells=fin["l1_cells"], l2_cells=fin["l2_cells"],
                       l2_reduction_pct=100.0 * (1 - fin["l2_cells"] / max(fin["l1_cells"], 1)))
            verdict = {1: "EQUIVALENT", 0: "NOT_EQUIVALENT", 2: "UNKNOWN"}
            def status(values):
                return verdict[0 if 0 in values else 1 if all(v == 1 for v in values) else 2]
            tiers = {"leaf": {"status": status([m["lec"] for m in mem.values()]), "certificates": len(self.cert_digests)},
                     "local": {"status": status([fin["region_local_verdict"], *ulecs]), "macro_types": len(uid_of),
                               "region_types": fin["region_local_types"], "region_pairs": fin["region_local_pairs"]},
                     "inter_region": {"status": verdict[fin["miter_verdict"]], "pairs": fin["miter_pairs"]}}
        return {"design": self.design.get("name", "design"), "soc": soc, "tiles": types, "tile_rows": tile_rows, "partitions": [],
                "totals": {**tot, "power_mw": (tot["dyn_uw"] + tot["leak_uw"]) * 1e-3, "ilm_reduction_pct": 100.0 * (1 - tot["ilm_cells"] / max(tot["full_cells"], 1))}, "global": fin,
                "lec": {"tile_certificates": [self.cert_digests.get(i) for i in range(len(self.tasks))], "macro_certificates": [ty["cert"] for ty in types if ty["composed"]],
                        "boundary_miter": {"verdict": fin["miter_verdict"], "detail": fin["miter_detail"], "pairs": fin["miter_pairs"]}, "status": "EQUIVALENT" if lec_ok else "NOT_EQUIVALENT_OR_NOT_RUN",
                        **({"tiers": tiers} if tiers else {})},
                "cluster": {"workers": workers, "worker_peak_rss_mb": dict(self.worker_peaks), "master_peak_rss_mb": peak, "tiles": len(self.tasks), "retries": self.retries, "mb_received": self.bytes_in / 1048576.0,
                            "seconds_tiles": t_tiles, "seconds_finish": t_fin, "seconds": time.time() - t_start, "dag": self.dag, "transport": TRANSPORT},
                "parts": []}

    # ---------------------------------------------------------------- server side
    def _handle(self, sock):
        conn = None
        sent_params = False
        transfer_stats = False
        try:
            conn = Connection(sock, self.authkey, server=True)
            while True:
                h, sizes = recv_header(conn)
                if h["op"] == "pull":
                    if sizes:
                        raise ProtocolError("unexpected pull payload")
                    payload = ()
                    with self.lock:
                        worker = h["worker"]
                        self.connected.add(worker); self._expire_leases()
                        reserved = sum(self.fault_pulls.values())
                        if self.pending and not self.stop and (worker in self.fault_pulls or len(self.pending) > reserved):
                            tid = self.pending.popleft(); t = self.tasks[tid]
                            t.update(state="leased", worker=worker, deadline=time.monotonic() + self.lease_s); t["attempts"] += 1
                            if worker in self.fault_pulls:
                                self.fault_pulls[worker] -= 1
                                if not self.fault_pulls[worker]:
                                    del self.fault_pulls[worker]
                            heapq.heappush(self.leases, (t["deadline"], tid, t["attempts"]))
                            reply = {"op": "task", "task": tid, "attempt": t["attempts"]}
                            payload = (pack_generator(t["gen"]),)
                            if not sent_params:
                                transfer_stats = h.get("push_stats") is True
                                reply.update(params=self.params, greedy_polish=self.greedy_polish,
                                             library=self.hl.lib_hash.tobytes().hex(), push_stats=transfer_stats)
                                sent_params = True
                        elif self.done >= len(self.tasks) or self.stop:
                            reply = {"op": "done"}
                        else:
                            reply = {"op": "wait", "sleep": 0.2}
                    send_msg(conn, reply, payload)
                    if reply["op"] == "done":
                        return
                elif h["op"] == "push":
                    with self.cv:
                        self.inflight_acks += 1
                    try:
                        accepted = self._accept_push(h, conn, sizes, transfer_stats)
                        send_msg(conn, {"op": "ack", "accepted": accepted, "done": self.done >= len(self.tasks)})
                    finally:
                        with self.cv:
                            self.inflight_acks -= 1
                            self.cv.notify_all()
                else:
                    raise ProtocolError("unexpected cluster operation")
        except (EOFError, OSError, KeyError, TypeError, ValueError, struct.error):
            return
        finally:
            if conn:
                conn.close()
            else:
                sock.close()
            with self.cv:
                self.clients.discard(sock)
                self.cv.notify_all()

    def _expire_leases(self):                                  # caller holds the lock
        now = time.monotonic()
        while self.leases and self.leases[0][0] < now:
            _, tid, attempt = heapq.heappop(self.leases)
            t = self.tasks[tid]
            if t["state"] == "leased" and t["attempts"] == attempt:
                self._requeue(t)

    def _requeue(self, task):
        if task["attempts"] >= self.max_attempts:
            task["state"] = "failed"; self.done += 1
        else:
            task["state"] = "pending"; self.pending.appendleft(task["id"]); self.retries += 1
        self.cv.notify_all()

    def _shared_payloads(self, h):
        from evohdl.eda import native_hier as nh
        name = h.get("shared", "")
        if not self.shared_dir or not re.fullmatch(r"[\da-f]{32}\.evt", name):
            raise ProtocolError("invalid shared tile filename")
        root = Path(self.shared_dir).resolve()
        path = (root / name).resolve()
        if path.parent != root or not path.is_file() or nh.verify_store(path) != len(h["records"]):
            raise ProtocolError("invalid shared tile file")
        records = nh.store_extents(path)
        if [[k, rid] for k, rid, _, _ in records] != h["records"]:
            raise ProtocolError("shared tile descriptors differ")
        with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_COPY) as data:
            for _, _, off, n in records:
                with memoryview(data)[off:off + n] as payload:
                    yield payload

    def _stream_payloads(self, conn, sizes):
        for size in sizes:
            with recv_blob(conn, size, os.path.dirname(self.store_path)) as data:
                yield data

    def _accept_push(self, h, conn, sizes, transfer_stats):
        tid = h["task"]; res = h["result"]
        ports, worker, seconds = h["ports"], h["worker"], h["seconds"]
        ok = res.get("rc") == 0 and res.get("ok") == 1
        if type(tid) is not int or not 0 <= tid < len(self.tasks):
            raise ProtocolError("unknown task")
        records = h["records"]
        if len(records) > 3 or (h.get("shared") and sizes) or (not h.get("shared") and len(records) != len(sizes)):
            raise ProtocolError("invalid tile record descriptors")
        if ok:
            rid = int(res["id"], 16)
            kinds = sorted(kind for kind, _ in records)
            if kinds != ([1, 2, 3] if self.params.get("lec", 1) > 0 else [1, 2]) or any(k != 3 and i != rid for k, i in records):
                raise ProtocolError("missing tile records or inconsistent ids")
        elif records:
            raise ProtocolError("failed task sent tile records")
        with self.cv:
            t = self.tasks[tid]
            accept = t["state"] == "leased" and t["attempts"] == h["attempt"] and t["worker"] == worker
            if accept:
                t["state"] = "receiving"
        cert = None
        try:
            conn.sock.settimeout(max(10., min(60., self.lease_s)))
            if not h.get("shared") or accept:
                payloads = self._shared_payloads(h) if h.get("shared") else self._stream_payloads(conn, sizes)
                with closing(payloads):
                    for (kind, rec_id), blob in zip(records, payloads):
                        if not accept:
                            continue
                        if kind == 3:
                            cert = parse_certificate(blob)
                            if (cert["library_sha256"] != self.hl.lib_hash.tobytes().hex()
                                    or int.from_bytes(bytes.fromhex(cert["spec_sha256"])[:8], "little") != rid
                                    or int.from_bytes(bytes.fromhex(cert["key_sha256"])[:8], "little") != rec_id
                                    or cert["verdict"] != {0: "NOT_EQUIVALENT", 1: "EQUIVALENT", 2: "UNKNOWN"}.get(res["lec"])):
                                raise ProtocolError("tile certificate differs from task result")
                        if self.keep_mapped or kind != 1:
                            self.store.put(kind, rec_id, blob)
            stats = h
            if transfer_stats:
                stats, extra = recv_header(conn)
                if stats.get("op") != "push_stats" or extra:
                    raise ProtocolError("missing worker transfer statistics")
            peak_rss = float(stats["worker_peak_rss_mb"])
            if not math.isfinite(peak_rss) or peak_rss < 0:
                raise ProtocolError("invalid worker peak RSS")
        except BaseException:
            if accept:
                with self.cv:
                    self._requeue(t)
            raise
        finally:
            conn.sock.settimeout(None)
        if not accept:
            return False
        with self.cv:
            if cert is not None:
                self.cert_digests[tid] = cert
            t["state"] = "done" if ok else "failed"
            t["meta"] = {"id": res.get("id"), "ports": ports, "result": res, "worker": worker, "seconds": seconds} if ok else {"error": res}
            self.done += 1; self.bytes_in += sum(sizes)
            self.worker_peaks[worker] = max(self.worker_peaks.get(worker, 0.0), peak_rss)
            n_done, n = self.done, len(self.tasks)
            self.cv.notify_all()
        if self.progress:
            self.progress({"phase": "tiles", "done": n_done, "total": n, "tile": self.tasks[tid]["name"], "ok": ok, "worker": h["worker"],
                           "ands": res.get("ands_spec"), "seconds": h["seconds"]})
        return True

    def _accept_loop(self):
        while not self.stop:
            try:
                sock = self.listener.accept_socket()
            except socket.timeout:
                continue
            except OSError:
                return
            with self.cv:
                self.clients.add(sock)
            self.threads = [th for th in self.threads if th.is_alive()]
            th = threading.Thread(target=self._handle, args=(sock,), daemon=True); th.start(); self.threads.append(th)

    # ---------------------------------------------------------------- orchestration
    def run(self, workers: int = 4, timeout: float = 7200.0, die_after: Optional[Dict[int, int]] = None, worker_env: Optional[dict] = None) -> dict:
        from evohdl.eda import native_hier as nh
        from evohdl.eda.liberty import load_liberty
        t_start = time.time()
        procs, accept_thread = [], None
        # Reserve leases for the crash hook so fast workers cannot finish the test before it fires.
        self.fault_pulls = {f"w{i}": n for i, n in (die_after or {}).items() if 0 <= i < workers and n > 0}
        try:
            if self.soc is None:
                self.hl = nh.HierLib(load_liberty(self.lib_path))
            self.store = nh.TileStoreW(self.store_path, create=True)
            accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
            accept_thread.start()
            for i in range(workers):
                host = "127.0.0.1" if self.address[0] == "0.0.0.0" else self.address[0]
                cmd = [sys.executable, "-m", "distributed.worker", "--connect", f"{host}:{self.address[1]}", "--lib", self.lib_path, "--id", f"w{i}"]
                for flag, value in (("--cache-dir", self.worker_cache), ("--shared-dir", self.shared_dir), ("--s3-sync", self.s3_sync)):
                    if value:
                        cmd.extend([flag, os.path.abspath(value) if flag != "--s3-sync" else value])
                if die_after and i in die_after:
                    cmd += ["--die-after", str(die_after[i])]
                env = {**os.environ, **(worker_env or {}), "EVOHDL_CLUSTER_KEY": self.authkey.hex(),
                       "PYTHONPATH": ROOT + os.pathsep + os.environ.get("PYTHONPATH", "")}
                procs.append(subprocess.Popen(cmd, env=env, cwd=ROOT))
            with self.cv:
                end = time.monotonic() + timeout
                while self.done < len(self.tasks) or self.inflight_acks:
                    self._expire_leases()
                    if self.fault_pulls:
                        for i, proc in enumerate(procs):
                            if proc.poll() is not None:
                                self.fault_pulls.pop(f"w{i}", None)
                    if time.monotonic() > end:
                        raise TimeoutError("cluster run timed out")
                    if workers and all(p.poll() is not None for p in procs) and self.done < len(self.tasks) and not self.clients:
                        raise RuntimeError("all local workers exited before completing their tasks")
                    self.cv.wait(0.5)
        finally:
            self.stop = True
            self.listener.close()
            if accept_thread:
                accept_thread.join()
            if sys.exc_info()[0] is None:
                if not workers:
                    with self.cv:
                        self.cv.wait_for(lambda: not self.clients, timeout=1.)
                for p in procs:
                    try:
                        p.wait(timeout=max(20., end - time.monotonic()) if self.s3_sync else 20.)
                    except subprocess.TimeoutExpired:
                        p.kill()
            for p in procs:
                if p.poll() is None:
                    p.kill()
                p.wait()
            with self.cv:
                clients = tuple(self.clients)
            for sock in clients:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            for th in self.threads:
                th.join()
            if self.store:
                self.store.close()
            if self.s3_sync and any(p.returncode and not (die_after and i in die_after and p.returncode == 17) for i, p in enumerate(procs)):
                if sys.exc_info()[0] is None:
                    raise RuntimeError("a worker failed while completing S3 synchronization")
        t_tiles = time.time() - t_start
        failed = [t for t in self.tasks if t["state"] != "done"]
        if failed:
            raise RuntimeError("tile task(s) failed: " + ", ".join(f"{t['name']}: {t['meta']}" for t in failed))
        if self.soc is not None:
            if self.progress:
                self.progress({"phase": "finish", "done": len(self.tasks), "total": len(self.tasks)})
            return self._finish_soc(workers, t_start, t_tiles)
        # ---- counts, totals, partition table
        parts, rows, tot = [], [], {"and_nodes": 0.0, "mapped_cells": 0.0, "area_um2": 0.0, "dyn_uw": 0.0, "leak_uw": 0.0, "ilm_cells": 0.0, "full_cells": 0.0}
        for p, t in zip(self.design["partitions"], self.tasks):
            m = t["meta"]; r = m["result"]; ni, no, co = m["ports"]
            cnt = int(p["count"]) if p.get("count") else max(1, math.ceil(float(p["target_ands"]) / max(r["ands_spec"], 1)))
            parts.append({"id": int(m["id"], 16), "ni": ni, "no": no, "chain_off": co, "count": cnt, "lec": r["lec"]})
            rows.append({"name": t["name"], "kind": p.get("kind"), "instances": cnt, "tile_ands": r["ands_spec"], "tile_cells": r["cells"] + r["ffs"], "tile_area_um2": r["area_um2"],
                         "tile_power_mw": (r["dyn_uw"] + r["leak_uw"]) * 1e-3, "tile_wns_ns": r["wns_ns"], "tile_min_period_ns": r["min_period_ns"], "lec": {1: "EQUIVALENT", 0: "NOT_EQUIVALENT"}.get(r["lec"], "NOT_RUN"),
                         "ilm_reduction_pct": r["ilm_reduction_pct"], "worker": m["worker"], "tile_seconds": m["seconds"], "attempts": t["attempts"], "module_id": m["id"]})
            tot["and_nodes"] += cnt * r["ands_spec"]; tot["mapped_cells"] += cnt * (r["cells"] + r["ffs"]); tot["area_um2"] += cnt * r["area_um2"]
            tot["dyn_uw"] += cnt * r["dyn_uw"]; tot["leak_uw"] += cnt * r["leak_uw"]; tot["ilm_cells"] += cnt * (r["ilm_cells"] + r["ilm_ffs"]); tot["full_cells"] += cnt * (r["cells"] + r["ffs"])
        if self.progress:
            self.progress({"phase": "finish", "done": len(self.tasks), "total": len(self.tasks)})
        # ---- master-side global closure + LEC over the stitched ILM shells
        hl = self.hl
        t1 = time.time()
        fin = nh.finish_hier(hl, self.params, self.store_path, parts)
        t_fin = time.time() - t1
        _, peak = nh.rss_mb()
        lec_ok = all(p["lec"] == 1 for p in parts) and fin["miter_verdict"] == 1
        return {"design": self.design.get("name", "design"), "partitions": rows, "totals": {**tot, "power_mw": (tot["dyn_uw"] + tot["leak_uw"]) * 1e-3,
                "ilm_reduction_pct": 100.0 * (1 - tot["ilm_cells"] / max(tot["full_cells"], 1))}, "global": fin,
                "lec": {"tile_certificates": [self.cert_digests.get(i) for i in range(len(self.tasks))], "boundary_miter": {"verdict": fin["miter_verdict"], "detail": fin["miter_detail"], "pairs": fin["miter_pairs"]},
                        "status": "EQUIVALENT" if lec_ok else "NOT_EQUIVALENT_OR_NOT_RUN"},
                "cluster": {"workers": workers, "worker_peak_rss_mb": dict(self.worker_peaks), "master_peak_rss_mb": peak, "tiles": len(self.tasks), "retries": self.retries, "mb_received": self.bytes_in / 1048576.0,
                            "seconds_tiles": t_tiles, "seconds_finish": t_fin, "seconds": time.time() - t_start, "dag": self.dag, "transport": TRANSPORT},
                "parts": parts}


def run_cluster(design: dict, store_path: str, workers: int = 4, params: Optional[dict] = None, **kw) -> dict:
    run_kw = {k: kw.pop(k) for k in ("timeout", "die_after", "worker_env") if k in kw}
    m = Master(design, store_path, params=params, **kw)
    return m.run(workers=workers, **run_kw)


PROFILES = {
    "fast": {"effort": 0, "rounds": 1, "size_iters": 4, "pareto_k": 0, "recovery": 1, "act_words": 2, "max_cuts": 5},
    "balanced": {"effort": 1, "rounds": 1, "size_iters": 12, "pareto_k": 2, "recovery": 2, "act_words": 4, "max_cuts": 6},
    "quality": {"effort": 2, "rounds": 2, "size_iters": 20, "pareto_k": 3, "recovery": 3, "act_words": 8, "max_cuts": 8},
}


def measure_sizes(members: dict) -> Dict[str, int]:
    """Exact AND count of every member (generated once in the master, then dropped: members are small by construction)."""
    from distributed.worker import build_tile
    sizes = {}
    for n, g in members.items():
        nat = build_tile(g)[0]
        sizes[n] = int(nat.info()["ands"]); del nat
    return sizes


def build_soc_design(gates: float, irregular: bool, tile_ands: int, seed: int, macro_cfg: dict, ni: int = 128, nout: int = 64) -> dict:
    """--gates N -> hierarchical SoC (members x blocks) of at least N AND nodes, or the zero-dedup irregular design."""
    from distributed import macro as mc
    if irregular:
        d = mc.irregular_soc(gates, tile_ands, ni, nout, seed); d["irregular"] = True; d["macro"] = {"target": 0}
        return d
    d = mc.default_soc(gates)
    sizes = measure_sizes(d["members"])
    d = mc.default_soc(gates * 1.002, sizes); d["sizes"] = sizes; d["macro"] = macro_cfg
    blk = d["blocks"][0]; pa = sum(sizes[m] for m in blk["pattern"])
    for _ in range(8):                                                  # guarantee total >= gates (the repeat counts come from rounded member sizes)
        total = sum(int(b["repeat"]) * sum(sizes[m] for m in b["pattern"]) for b in d["blocks"])
        if total >= gates:
            break
        blk["repeat"] = int(blk["repeat"]) + max(1, -(-int(gates - total) // pa))
    return d


def print_soc_summary(res: dict) -> None:
    s, c, g, t = res["soc"], res["cluster"], res["global"], res["totals"]
    print(f"\n== {res['design']} ==")
    print(f"  {t['and_nodes']:,.0f} AND nodes in {s['instances']:,} member instances -> {s['total_tiles']:,} tiles ({s['tile_ands_min']:,}..{s['tile_ands_max']:,} ANDs, avg {s['tile_ands_avg']:,.0f}); "
          f"{s['unique_tiles']} unique tiles, dedup ratio {s['dedup_ratio']:.1f}x (hit rate {100 * s['dedup_hit_rate']:.2f}%); {s['unique_member_specs']} unique member specs synthesised")
    print(f"  area {t['area_um2']:,.0f} um^2, power {t['power_mw']:,.2f} mW, global WNS {g['global_wns_ns']:+.3f} ns (min period {g['min_period_ns']:.3f} ns), ILM reduction {t['ilm_reduction_pct']:.1f}%")
    print(f"  LEC: {res['lec']['status']} (member certificates + macro certificates + top boundary miter: {g['miter_detail']})")
    if "regions" in s:
        print(f"  {s['regions']:,} regions ({s['unique_regions']:,} unique), L1 {t['l1_cells']:,} cells, L2 {t['l2_cells']:,} cells "
              f"({t['l2_reduction_pct']:.2f}% reduction), {g['miter_pairs']:,} inter-region cut-point pairs")
    print(f"  master peak RSS {c['master_peak_rss_mb']:.0f} MB; worker peak RSS " + ", ".join(f"{k} {v:.0f}" for k, v in sorted(c['worker_peak_rss_mb'].items())) + f" MB; master integer buffers {s['master_buffer_bytes'] / 1048576:.2f} MB; wall {c['seconds']:.1f} s")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--design", default=None, help="design spec JSON (partitions, or members + blocks)"); ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--gates", type=float, default=0, help="v14: build a hierarchical SoC of >= this many AND nodes (macro-tile mode); with --irregular a zero-dedup design")
    ap.add_argument("--irregular", action="store_true", help="every tile structurally unique (own seeded random topology), no macro clustering, assert dedup hit rate == 0")
    ap.add_argument("--tile-ands", type=int, default=80_000, help="--irregular tile size"); ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--macro-min", type=int, default=200_000); ap.add_argument("--macro-target", type=int, default=300_000); ap.add_argument("--macro-max", type=int, default=500_000)
    ap.add_argument("--profile", choices=list(PROFILES), default="balanced")
    ap.add_argument("--listen", "--master-bind", dest="listen", default="127.0.0.1:0")
    ap.add_argument("--store", default=os.path.join(ROOT, "build", "cluster", "master.evt"))
    ap.add_argument("--region-tiles", type=int, choices=range(33), default=None)
    ap.add_argument("--worker-cache"); ap.add_argument("--shared-dir"); ap.add_argument("--s3-sync")
    ap.add_argument("--lib", default=None); ap.add_argument("--period", type=float, default=8.0); ap.add_argument("--json", default=None)
    ap.add_argument("--lease-s", type=float, default=900.0); ap.add_argument("--no-lec", action="store_true"); ap.add_argument("--timeout", type=float, default=7200.0)
    a = ap.parse_args(argv)
    if not a.design and a.gates <= 0:
        ap.error("give --design FILE or --gates N")
    Path(a.store).resolve().parent.mkdir(parents=True, exist_ok=True)
    host, port = a.listen.rsplit(":", 1)
    params = {**PROFILES[a.profile], "period": a.period, "freq_mhz": 1000.0 / a.period, "lec": 0 if a.no_lec else 1, "global_size": 1}
    if a.gates > 0:
        design = build_soc_design(a.gates, a.irregular, a.tile_ands, a.seed, {"min": a.macro_min, "target": a.macro_target, "max": a.macro_max})
    else:
        with open(a.design, encoding="utf-8") as file:
            design = json.load(file)
    if "members" in design and (a.region_tiles is not None or a.gates > 0):
        design["region_tiles"] = 32 if a.region_tiles is None else a.region_tiles
    key = os.environ.get("EVOHDL_CLUSTER_KEY")
    m = Master(design, a.store, params=params, lib_path=a.lib, lease_s=a.lease_s, host=host, port=int(port),
               authkey=bytes.fromhex(key) if key else None, worker_cache=a.worker_cache, shared_dir=a.shared_dir, s3_sync=a.s3_sync,
               progress=lambda e: print("  ", e, flush=True))
    print(f"master listening on {m.address[0]}:{m.address[1]}", flush=True)
    if not key and not a.workers:
        print(f"worker environment EVOHDL_CLUSTER_KEY={m.authkey.hex()}", flush=True)
    res = m.run(workers=a.workers, timeout=a.timeout)
    if res.get("soc"):
        print_soc_summary(res)
    else:
        print(json.dumps({k: res[k] for k in ("design", "totals", "lec", "cluster")}, indent=1, default=str)[:6000])
    if a.json:
        with open(a.json, "w", encoding="utf-8") as file:
            json.dump(res, file, indent=1, default=str)
    return 0 if res["lec"]["status"] == "EQUIVALENT" else 1


if __name__ == "__main__":
    sys.exit(main())
