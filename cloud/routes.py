"""Framework-independent HTTP routing of the cloud API.  `Api.handle(method, path, headers, body) -> (status, content_type, body_bytes)`; the stdlib server
(cloud/api_server.py) and the FastAPI app (same file) are thin adapters around it, so both expose exactly the same routes."""
from __future__ import annotations

import json
import os
import re
from typing import Dict, Tuple
from urllib.parse import parse_qs, urlparse

from cloud.service import ARTIFACTS, JOB_TYPES, PRICING, TARGETS, UC, AuthError, JobManager, Ledger, QuotaError

MAX_BODY = 64 * 1024 * 1024
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
CT = {".json": "application/json", ".v": "text/plain; charset=utf-8", ".txt": "text/plain; charset=utf-8", ".html": "text/html; charset=utf-8", ".log": "text/plain; charset=utf-8"}


def _json(status: int, obj) -> Tuple[int, str, bytes]:
    return status, "application/json", json.dumps(obj, default=str).encode()


class Api:
    def __init__(self, manager: JobManager, ledger: Ledger, admin_token: str = ""):
        self.m, self.ledger, self.admin_token = manager, ledger, admin_token

    def _acc(self, headers: Dict[str, str]) -> str:
        h = headers.get("authorization", "")
        return self.ledger.auth(h[7:].strip() if h.lower().startswith("bearer ") else None)

    def handle(self, method: str, path: str, headers: Dict[str, str], body: bytes) -> Tuple[int, str, bytes]:
        headers = {k.lower(): v for k, v in headers.items()}
        u = urlparse(path); p = u.path.rstrip("/") or "/"
        try:
            if len(body) > MAX_BODY:
                return _json(413, {"error": "request too large"})
            if method == "GET" and p == "/":
                return 200, CT[".html"], open(os.path.join(STATIC, "index.html"), "rb").read()
            if method == "GET" and p == "/healthz":
                from evohdl.eda import native_hier
                return _json(200, {"ok": True, "native_kernel": native_hier.available()})
            if method == "GET" and p == "/api/pricing":
                return _json(200, {"pricing": self.m.pricing, "targets": TARGETS, "job_types": JOB_TYPES, "credit_uc": UC})
            if p.startswith("/api/admin/"):
                if not self.admin_token or headers.get("x-admin-token") != self.admin_token:
                    return _json(403, {"error": "admin token required"})
                d = json.loads(body or b"{}")
                if p == "/api/admin/accounts" and method == "POST":
                    aid, tok = self.ledger.create_account(d.get("name", "account"), int(float(d.get("credits", 0)) * UC))
                    return _json(201, {"account": aid, "token": tok, "balance_uc": self.ledger.balance(aid)})
                if p == "/api/admin/topup" and method == "POST":
                    return _json(200, {"balance_uc": self.ledger.topup(d["account"], int(float(d["credits"]) * UC))})
                return _json(404, {"error": "not found"})
            acc = self._acc(headers)
            if method == "GET" and p == "/api/account":
                return _json(200, {"account": acc, "balance_uc": self.ledger.balance(acc), "balance_credits": self.ledger.balance(acc) / UC, "ledger": self.ledger.entries(acc)})
            if method == "POST" and p == "/api/jobs":
                jid = self.m.submit(acc, json.loads(body))
                return _json(202, {"job": jid, "status": "queued", "balance_uc": self.ledger.balance(acc)})
            if method == "GET" and p == "/api/jobs":
                return _json(200, {"jobs": self.m.list_jobs(acc)})
            m = re.fullmatch(r"/api/jobs/(job_[0-9a-f]+)", p)
            if method == "GET" and m:
                return _json(200, self.m.status(acc, m.group(1)))
            m = re.fullmatch(r"/api/jobs/(job_[0-9a-f]+)/artifacts/([A-Za-z0-9_.]+)", p)
            if method == "GET" and m:
                path_ = self.m.artifact_path(acc, m.group(1), m.group(2))
                return 200, CT.get(os.path.splitext(path_)[1], "application/octet-stream"), open(path_, "rb").read()
            if method == "POST" and p == "/api/receipts/verify":
                return _json(200, {"valid": self.m.verify_receipt(json.loads(body))})
            return _json(404, {"error": "not found"})
        except AuthError as e:
            return _json(401, {"error": str(e)})
        except QuotaError as e:
            return _json(402, {"error": str(e)})
        except (ValueError, TypeError, json.JSONDecodeError) as e:
            return _json(400, {"error": str(e)})
        except KeyError as e:
            return _json(404, {"error": f"not found: {e}"})
