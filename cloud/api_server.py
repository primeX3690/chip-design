"""EvoHDL cloud API server.

    python cloud/api_server.py --dev                      # demo account printed at start-up, dashboard at http://127.0.0.1:8080/
    EVOHDL_ADMIN_TOKEN=... EVOHDL_RECEIPT_KEY=... python cloud/api_server.py --host 0.0.0.0 --port 8080 --workdir /data

With FastAPI + uvicorn installed (see cloud/requirements.txt, used by the Dockerfile) the app is served by uvicorn with an async worker queue in front of the job manager;
without them (or with --stdlib) the SAME routes are served by a threaded standard-library HTTP server.  FastAPI is a thin adapter over cloud.routes.Api -- the
FastAPI path is NOT exercised by the test-suite in the build sandbox (no fastapi installed there); the routes / metering / ledger are, through the stdlib server.
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from cloud.routes import Api  # noqa: E402
from cloud.service import UC, JobManager, Ledger  # noqa: E402


def build_api(workdir: str, admin_token: str = "", max_parallel: int = 2, receipt_key: bytes = None) -> Api:
    os.makedirs(workdir, exist_ok=True)
    ledger = Ledger(os.path.join(workdir, "ledger.db"))
    return Api(JobManager(os.path.join(workdir, "jobs"), ledger, max_parallel=max_parallel, receipt_key=receipt_key), ledger, admin_token)


def make_handler(api: Api):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _do(self, method):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else b""
            status, ct, out = api.handle(method, self.path, dict(self.headers.items()), body)
            self.send_response(status); self.send_header("Content-Type", ct); self.send_header("Content-Length", str(len(out))); self.send_header("Cache-Control", "no-store")
            self.end_headers(); self.wfile.write(out)

        def do_GET(self):
            self._do("GET")

        def do_POST(self):
            self._do("POST")

        def log_message(self, *a):
            pass
    return H


def serve_stdlib(api: Api, host: str, port: int) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((host, port), make_handler(api))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def create_fastapi_app(api: Api):                      # pragma: no cover - needs fastapi (not installed in the build sandbox)
    from fastapi import FastAPI, Request, Response
    from fastapi.concurrency import run_in_threadpool
    app = FastAPI(title="EvoHDL cloud", version="13")

    @app.api_route("/{full_path:path}", methods=["GET", "POST"])
    async def catch_all(request: Request, full_path: str):
        body = await request.body()
        path = request.url.path + (("?" + request.url.query) if request.url.query else "")
        status, ct, out = await run_in_threadpool(api.handle, request.method, path, dict(request.headers), body)
        return Response(content=out, status_code=status, media_type=ct)
    return app


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--workdir", default=os.path.join(ROOT, "build", "cloud")); ap.add_argument("--parallel", type=int, default=2)
    ap.add_argument("--dev", action="store_true", help="create a demo account with 50 credits and an admin token, print them")
    ap.add_argument("--stdlib", action="store_true", help="force the standard-library server")
    a = ap.parse_args(argv)
    admin = os.environ.get("EVOHDL_ADMIN_TOKEN", "")
    api = build_api(a.workdir, admin, a.parallel)
    if a.dev:
        admin = admin or "dev-admin"; api.admin_token = admin
        aid, tok = api.ledger.create_account("demo", 50 * UC)
        print(f"DEV MODE  account {aid}  token {tok}  (50 credits)  admin token {admin}", flush=True)
    try:
        if a.stdlib:
            raise ImportError
        import uvicorn
        uvicorn.run(create_fastapi_app(api), host=a.host, port=a.port)
    except ImportError:
        srv = serve_stdlib(api, a.host, a.port)
        print(f"serving on http://{a.host}:{srv.server_address[1]}/ (standard-library server)", flush=True)
        threading.Event().wait()
    return 0


if __name__ == "__main__":
    sys.exit(main())
