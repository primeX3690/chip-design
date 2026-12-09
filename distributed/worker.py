"""Stateless cluster worker: pulls a ready tile task from the master, synthesises / power-aware maps / LR-sizes / LEC-proves / ILM-extracts it with the C++ kernel
(one tile at a time, <= 500k ANDs), pushes back the compact records (mapped netlist, ILM shell, SAT-proof certificate) and forgets everything.

    python -m distributed.worker --connect HOST:PORT --lib libs/sky130_hd_usable.lib        (shared key in $EVOHDL_CLUSTER_KEY, hex)
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from distributed.protocol import connect, recv_msg, send_msg  # noqa: E402


def build_tile(gen: dict):
    """-> (native AIG, ni, no, chain_off) for a task's generator description."""
    from evohdl.eda import native_hier as nh
    if gen["kind"] == "mac":
        w = int(gen["w"])
        return nh.gen_mac_pipe(w, int(gen.get("rows_per_stage", 4))), 4 * w, 2 * w, 2 * w
    ni, no = int(gen.get("ni", 128)), int(gen.get("nout", 64))
    return nh.gen_irregular(int(gen["seed"]), int(gen["ands"]), ni, no, int(gen.get("reg_every", 300)), int(gen.get("regs_rank", 192))), ni, no, 0


def serve(host: str, port: int, authkey: bytes, lib_path: str, wid: str, die_after: int = 0, quiet: bool = False) -> int:
    from evohdl.eda import native_hier as nh
    from evohdl.eda.liberty import load_liberty
    hl = nh.HierLib(load_liberty(lib_path))
    conn = connect(host, port, authkey)
    tmp = tempfile.mkdtemp(prefix=f"evohdl_{wid}_")
    got = 0
    try:
        while True:
            send_msg(conn, {"op": "pull", "worker": wid})
            h, _ = recv_msg(conn)
            if h["op"] == "done":
                return 0
            if h["op"] == "wait":
                time.sleep(float(h.get("sleep", 0.2))); continue
            got += 1
            if die_after and got >= die_after:           # fault-injection hook: crash while holding a lease, push nothing
                os._exit(17)
            t0 = time.time()
            nat, ni, no, co = build_tile(h["gen"])
            store = os.path.join(tmp, f"t{h['task']}.evt")
            res = nh.run_tile(hl, nat, h["params"], store)
            blobs, meta = [], []
            if res.get("rc") == 0:
                for kind, rid, size in nh.store_list(store):
                    blobs.append(nh.store_get(store, kind, rid) or b""); meta.append([kind, rid])
            try:
                os.remove(store)
            except OSError:
                pass
            del nat
            send_msg(conn, {"op": "push", "task": h["task"], "worker": wid, "result": res, "records": meta, "ports": [ni, no, co], "seconds": time.time() - t0,
                            "worker_peak_rss_mb": nh.rss_mb()[1]}, blobs)
            recv_msg(conn)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            conn.close()
        except Exception:
            pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--connect", required=True, help="HOST:PORT of the master")
    ap.add_argument("--lib", default=os.path.join(ROOT, "libs", "sky130_hd_usable.lib"))
    ap.add_argument("--id", default=f"w{os.getpid()}")
    ap.add_argument("--die-after", type=int, default=0, help="test hook: crash after receiving N tasks")
    a = ap.parse_args(argv)
    key = os.environ.get("EVOHDL_CLUSTER_KEY")
    if not key:
        print("worker: set EVOHDL_CLUSTER_KEY (hex shared key)", file=sys.stderr); return 2
    host, port = a.connect.rsplit(":", 1)
    return serve(host, int(port), bytes.fromhex(key), a.lib, a.id, a.die_after)


if __name__ == "__main__":
    sys.exit(main())
