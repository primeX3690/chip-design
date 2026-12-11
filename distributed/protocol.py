"""Authenticated TCP with bounded control frames and buffer-backed binary payloads."""
from __future__ import annotations

import hashlib
import hmac
import json
import mmap
import secrets
import socket
import struct
import tempfile
from contextlib import contextmanager
from typing import NamedTuple

MAX_FRAME = 1 << 30
MAX_HEADER = 1 << 20
MAGIC = b"EVOHDL15"
SIZE = struct.Struct("!Q")
DESCRIPTOR = struct.Struct("<BQ5I")


class ProtocolError(OSError):
    pass


class FilePayload(NamedTuple):
    file: object
    offset: int
    view: memoryview


def _read_into(sock, buf):
    with memoryview(buf) as view:
        pos = 0
        while pos < len(view):
            n = sock.recv_into(view[pos:])
            if not n:
                raise EOFError("cluster peer disconnected")
            pos += n


def _read(sock, size):
    buf = bytearray(size)
    _read_into(sock, buf)
    return buf


class Connection:
    def __init__(self, sock, key, server):
        self.sock = sock
        self.tx_seq = self.rx_seq = 0
        sock.settimeout(10)
        nonce = secrets.token_bytes(32)
        if server:
            sock.sendall(MAGIC + nonce)
            proof = _read(sock, 64)
            transcript = MAGIC + nonce + proof[:32]
            if not hmac.compare_digest(proof[32:], hmac.digest(key, b"client" + transcript, "sha256")):
                raise ProtocolError("cluster client authentication failed")
            sock.sendall(hmac.digest(key, b"server" + transcript, "sha256"))
        else:
            hello = _read(sock, len(MAGIC) + 32)
            if hello[:len(MAGIC)] != MAGIC:
                raise ProtocolError("unsupported cluster protocol")
            transcript = bytes(hello) + nonce
            sock.sendall(nonce + hmac.digest(key, b"client" + transcript, "sha256"))
            if not hmac.compare_digest(_read(sock, 32), hmac.digest(key, b"server" + transcript, "sha256")):
                raise ProtocolError("cluster server authentication failed")
        client_key = hmac.digest(key, b"upload" + transcript, "sha256")
        server_key = hmac.digest(key, b"download" + transcript, "sha256")
        self.tx_key, self.rx_key = (server_key, client_key) if server else (client_key, server_key)
        sock.settimeout(None)

    def send_frame(self, data):
        view = data.view if isinstance(data, FilePayload) else data
        length = SIZE.pack(len(view))
        mac = hmac.new(self.tx_key, SIZE.pack(self.tx_seq) + length, hashlib.sha256)
        mac.update(view)
        self.sock.sendall(length + mac.digest())
        if isinstance(data, FilePayload) and view:
            if self.sock.sendfile(data.file, offset=data.offset, count=len(view)) != len(view):
                raise ProtocolError("short tile file transfer")
        elif view:
            self.sock.sendall(view)
        self.tx_seq += 1

    def frame_header(self, limit, expected=None):
        header = _read(self.sock, SIZE.size + 32)
        size, = SIZE.unpack_from(header)
        if size > limit or (expected is not None and size != expected):
            raise ProtocolError("invalid cluster frame size")
        return size, header

    def read_frame(self, header, out):
        _read_into(self.sock, out)
        mac = hmac.new(self.rx_key, SIZE.pack(self.rx_seq) + header[:SIZE.size], hashlib.sha256)
        mac.update(out)
        if not hmac.compare_digest(mac.digest(), header[SIZE.size:]):
            raise ProtocolError("invalid cluster frame authentication")
        self.rx_seq += 1

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class Listener:
    def __init__(self, host, port, key):
        self.sock = socket.create_server((host, port))
        self.sock.settimeout(0.5)
        self.address = self.sock.getsockname()
        self.key = key

    def accept_socket(self):
        sock, _ = self.sock.accept()
        return sock

    def accept(self):
        while True:
            try:
                sock = self.accept_socket()
                break
            except socket.timeout:
                continue
        try:
            return Connection(sock, self.key, server=True)
        except BaseException:
            sock.close()
            raise

    def close(self):
        self.sock.close()


def listen(host, port, authkey):
    return Listener(host, port, authkey)


def connect(host, port, authkey):
    sock = socket.create_connection((host, port), timeout=10)
    try:
        return Connection(sock, authkey, server=False)
    except BaseException:
        sock.close()
        raise


def send_msg(conn, header, blobs=(), *, sizes=None):
    sizes = [len(b) for b in blobs] if sizes is None else list(sizes)
    control = json.dumps({**header, "_blobs": sizes}, separators=(",", ":")).encode()
    if len(control) > MAX_HEADER or any(not 0 <= n <= MAX_FRAME for n in sizes):
        raise ProtocolError("cluster message too large")
    conn.send_frame(control)
    for blob in blobs:
        conn.send_frame(blob)


def recv_header(conn):
    size, frame = conn.frame_header(MAX_HEADER)
    buf = bytearray(size)
    conn.read_frame(frame, buf)
    try:
        control = json.loads(buf)
        sizes = control.pop("_blobs")
    except (ValueError, AttributeError, KeyError, TypeError) as exc:
        raise ProtocolError("invalid cluster control frame") from exc
    if not isinstance(sizes, list) or any(type(n) is not int or not 0 <= n <= MAX_FRAME for n in sizes):
        raise ProtocolError("invalid cluster payload sizes")
    return control, sizes


def recv_msg(conn):
    control, sizes = recv_header(conn)
    blobs = []
    for size in sizes:
        _, frame = conn.frame_header(MAX_FRAME, size)
        data = bytearray(size)
        conn.read_frame(frame, data)
        blobs.append(bytes(data))
    return control, blobs


@contextmanager
def recv_blob(conn, size, directory):
    """Receive and authenticate a record in a temporary file-backed buffer."""
    _, frame = conn.frame_header(MAX_FRAME, size)
    if size == 0:
        conn.read_frame(frame, b"")
        yield b""
        return
    with tempfile.TemporaryFile(dir=directory) as f:
        f.truncate(size)
        with mmap.mmap(f.fileno(), size) as payload:
            conn.read_frame(frame, payload)
            yield payload


def pack_generator(gen):
    if gen["kind"] == "mac":
        return DESCRIPTOR.pack(0, 0, int(gen["w"]), int(gen.get("rows_per_stage", 4)), 0, 0, 0)
    return DESCRIPTOR.pack(1, int(gen["seed"]) & ((1 << 64) - 1), int(gen["ands"]), int(gen.get("ni", 128)),
                           int(gen.get("nout", 64)), int(gen.get("reg_every", 300)), int(gen.get("regs_rank", 192)))


def unpack_generator(blob):
    kind, seed, a, b, c, d, e = DESCRIPTOR.unpack(blob)
    if kind == 0:
        return {"kind": "mac", "w": a, "rows_per_stage": b}
    if kind == 1:
        return {"kind": "irregular", "seed": seed, "ands": a, "ni": b, "nout": c, "reg_every": d, "regs_rank": e}
    raise ProtocolError("unsupported generator")
