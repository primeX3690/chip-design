"""Wire protocol of the cluster: length-framed messages over `multiprocessing.connection` (TCP, HMAC-authenticated with a shared key).

A message is one JSON header frame followed by `len(header['_blobs'])` binary frames.  No pickle crosses the wire (the connection is built with
`multiprocessing.connection.Listener/Client`, whose default `send`/`recv` are pickle based; only the bytes API is used here).
This is the transport of the cluster simulator and of real multi-host runs; it is NOT gRPC / ZeroMQ (neither is installed in the build sandbox, and the
transport is one small module to swap -- send_msg / recv_msg are the only functions that touch the connection)."""
from __future__ import annotations

import json
from multiprocessing.connection import Client, Listener
from typing import List, Tuple

MAX_FRAME = 1 << 30


def send_msg(conn, header: dict, blobs: List[bytes] = ()) -> None:
    h = dict(header); h["_blobs"] = [len(b) for b in blobs]
    conn.send_bytes(json.dumps(h, separators=(",", ":")).encode())
    for b in blobs:
        conn.send_bytes(b)


def recv_msg(conn) -> Tuple[dict, List[bytes]]:
    h = json.loads(conn.recv_bytes(1 << 20).decode())
    sizes = h.pop("_blobs", [])
    return h, [conn.recv_bytes(MAX_FRAME) for _ in sizes]


def listen(host: str, port: int, authkey: bytes) -> Listener:
    return Listener((host, port), authkey=authkey, backlog=64)


def connect(host: str, port: int, authkey: bytes):
    return Client((host, port), authkey=authkey)
