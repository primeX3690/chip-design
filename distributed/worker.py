"""Stateless cluster worker: pulls a ready tile task from the master, synthesises / power-aware maps / LR-sizes / LEC-proves / ILM-extracts it with the C++ kernel
(one tile at a time, <= 500k ANDs), pushes back the compact records (mapped netlist, ILM shell, SAT-proof certificate) and forgets everything.

    python -m distributed.worker --connect HOST:PORT --lib libs/sky130_hd_usable.lib        (shared key in $EVOHDL_CLUSTER_KEY, hex)
"""
from __future__ import annotations

import argparse
import mmap
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from distributed.protocol import FilePayload, ProtocolError, connect, recv_msg, send_msg, unpack_generator  # noqa: E402


def build_tile(gen: dict):
    """-> (native AIG, ni, no, chain_off) for a task's generator description."""
    from evohdl.eda import native_hier as nh
    if gen["kind"] == "mac":
        w = int(gen["w"])
        return nh.gen_mac_pipe(w, int(gen.get("rows_per_stage", 4))), 4 * w, 2 * w, 2 * w
    ni, no = int(gen.get("ni", 128)), int(gen.get("nout", 64))
    return nh.gen_irregular(int(gen["seed"]), int(gen["ands"]), ni, no, int(gen.get("reg_every", 300)), int(gen.get("regs_rank", 192))), ni, no, 0


def _mapped_records(path, records):
    with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
        for _, _, offset, size in records:
            with memoryview(mapped)[offset:offset + size] as payload:
                yield FilePayload(f, offset, payload)


def _upload(s3_prefix, path):
    subprocess.run(["aws", "s3", "cp", str(path), f"{s3_prefix.rstrip('/')}/{path.name}",
                    "--only-show-errors"], check=True)


def serve(host: str, port: int, authkey: bytes, lib_path: str, wid: str, die_after: int = 0, quiet: bool = False,
          cache_dir=None, shared_dir=None, s3_prefix=None) -> int:
    from evohdl.eda import native_hier as nh
    from evohdl.eda.liberty import load_liberty
    hl = nh.HierLib(load_liberty(lib_path))
    conn = connect(host, port, authkey)
    if s3_prefix and (not s3_prefix.startswith("s3://") or not shutil.which("aws")):
        conn.close()
        raise ValueError("S3 mirroring requires an s3:// prefix and the AWS CLI")
    upload = ThreadPoolExecutor(max_workers=1) if s3_prefix else None
    pending = None
    got = 0
    try:
        while True:
            send_msg(conn, {"op": "pull", "worker": wid, "push_stats": True})
            h, blobs = recv_msg(conn)
            if h["op"] == "done":
                if pending:
                    pending[0].result()
                return 0
            if h["op"] == "wait":
                time.sleep(float(h.get("sleep", 0.2))); continue
            got += 1
            if die_after and got >= die_after:           # fault-injection hook: crash while holding a lease, push nothing
                os._exit(17)
            t0 = time.time()
            if got == 1:
                params = h["params"]
                greedy_polish = h.get("greedy_polish", True)
                transfer_stats = h.get("push_stats", False)
                if h.get("library") and h["library"] != hl.lib_hash.tobytes().hex():
                    raise ProtocolError("worker Liberty library differs from the master")
            gen = unpack_generator(blobs[0])
            fd, name = tempfile.mkstemp(prefix="tile-", suffix=".evt", dir=shared_dir or cache_dir)
            os.close(fd)
            store = Path(name)
            try:
                nat, ni, no, co = build_tile(gen)
                try:
                    res = nh.run_tile(hl, nat, params, store, greedy_polish=greedy_polish)
                finally:
                    del nat
                records = nh.store_extents(store) if res.get("rc") == 0 else []
                if pending:
                    pending[0].result()
                    pending[1].unlink(missing_ok=True)
                    pending = None
                msg = {"op": "push", "task": h["task"], "attempt": h["attempt"], "worker": wid, "result": res,
                       "records": [[k, rid] for k, rid, _, _ in records], "ports": [ni, no, co],
                       "seconds": time.time() - t0}
                if not transfer_stats:
                    msg["worker_peak_rss_mb"] = nh.rss_mb()[1]
                if shared_dir and records:
                    published = store.with_name(f"{uuid.uuid4().hex}.evt")
                    store.replace(published)
                    store = published
                    send_msg(conn, {**msg, "shared": store.name})
                else:
                    with closing(_mapped_records(store, records)) as mapped:
                        send_msg(conn, msg, mapped, sizes=[n for _, _, _, n in records])
                if transfer_stats:
                    send_msg(conn, {"op": "push_stats", "worker_peak_rss_mb": nh.rss_mb()[1]})
                ack, _ = recv_msg(conn)
                if upload and records and ack.get("accepted"):
                    pending = (upload.submit(_upload, s3_prefix, store), store)
                    store = None
                if ack.get("done"):
                    if pending:
                        pending[0].result()
                    return 0
            finally:
                if store is not None:
                    store.unlink(missing_ok=True)
    finally:
        conn.close()
        if upload:
            upload.shutdown(wait=True)
        if pending and pending[0].exception() is None:
            pending[1].unlink(missing_ok=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--connect", required=True, help="HOST:PORT of the master")
    ap.add_argument("--lib", default=os.path.join(ROOT, "libs", "sky130_hd_usable.lib"))
    ap.add_argument("--id", default=f"{socket.gethostname()}-{os.getpid()}")
    ap.add_argument("--cache-dir", help="local filesystem for mmap tile files")
    ap.add_argument("--shared-dir", help="shared POSIX filesystem visible to the master")
    ap.add_argument("--s3-sync", help="optional asynchronous upload of completed tiles to an s3:// prefix")
    ap.add_argument("--die-after", type=int, default=0, help="test hook: crash after receiving N tasks")
    a = ap.parse_args(argv)
    key = os.environ.get("EVOHDL_CLUSTER_KEY")
    if not key:
        print("worker: set EVOHDL_CLUSTER_KEY (hex shared key)", file=sys.stderr); return 2
    host, port = a.connect.rsplit(":", 1)
    return serve(host, int(port), bytes.fromhex(key), a.lib, a.id, a.die_after,
                 cache_dir=a.cache_dir, shared_dir=a.shared_dir, s3_prefix=a.s3_sync)


if __name__ == "__main__":
    sys.exit(main())
