"""
Core of the pay-as-you-go service (framework independent): accounts + micro-credit ledger, job queue, per-job metering and itemised signed receipts.

Metering (measured per job, not estimated): every job runs in its OWN subprocess (cloud/job_runner.py) that is reaped with os.wait4, so the kernel reports
exact CPU seconds (user + system, including the cluster workers the job spawned and waited for) and the peak resident set of the job.  The job also reports the
gate count it processed (AND nodes of the design it synthesised).  Charge = base + gates * rate + cpu_s * rate + peak_GB * wall_s * rate, in micro-credits
(1 credit = 1,000,000 uc).  A hold is placed at submission (jobs are refused with 402 when the balance cannot cover it) and settled to the actual cost.
Receipts are JSON + text, carry the SHA-256 of every delivered artifact and an HMAC-SHA256 signature (key: $EVOHDL_RECEIPT_KEY) so tampering is detectable.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from typing import Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UC = 1_000_000
PRICING = {"unit": "micro-credit (1 credit = 1,000,000 uc)", "base_uc": 5_000, "per_mgate_uc": 40_000, "per_cpu_s_uc": 2_000, "per_gb_s_uc": 300}
TARGETS = ["Area", "Balanced", "Delay", "Low-Power", "RL-Auto"]
JOB_TYPES = ["rtl", "yosys_json", "bench"]
ARTIFACTS = ["output_evohdl.v", "ppa_report.json", "lec_certificate.json", "receipt.json", "receipt.txt"]


class QuotaError(Exception):
    pass


class AuthError(Exception):
    pass


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class Ledger:
    """SQLite-backed accounts and micro-credit ledger (hold / settle / refund / top-up)."""

    def __init__(self, path: str):
        self.path = path; self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY, name TEXT, token_hash TEXT UNIQUE, balance_uc INTEGER, created REAL);
        CREATE TABLE IF NOT EXISTS ledger(id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT, ts REAL, kind TEXT, amount_uc INTEGER, job TEXT, memo TEXT, balance_after_uc INTEGER);
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, account TEXT, type TEXT, target TEXT, name TEXT, status TEXT, created REAL, started REAL, finished REAL,
                                        gates REAL, cpu_s REAL, peak_mb REAL, wall_s REAL, cost_uc INTEGER, held_uc INTEGER, error TEXT);
        """)
        self.db.commit()

    def _entry(self, acc, kind, amount, job=None, memo=""):
        bal = self.db.execute("SELECT balance_uc FROM accounts WHERE id=?", (acc,)).fetchone()[0]
        self.db.execute("INSERT INTO ledger(account,ts,kind,amount_uc,job,memo,balance_after_uc) VALUES(?,?,?,?,?,?,?)", (acc, time.time(), kind, amount, job, memo, bal))

    def create_account(self, name: str, credits_uc: int) -> Tuple[str, str]:
        with self.lock:
            aid = "acct_" + secrets.token_hex(6); token = "evo_" + secrets.token_urlsafe(24)
            self.db.execute("INSERT INTO accounts VALUES(?,?,?,?,?)", (aid, name, _sha(token.encode()), 0, time.time()))
            self.db.commit()
            if credits_uc:
                self.topup(aid, credits_uc, "initial credits")
            return aid, token

    def auth(self, token: Optional[str]) -> str:
        if not token:
            raise AuthError("missing bearer token")
        with self.lock:
            r = self.db.execute("SELECT id FROM accounts WHERE token_hash=?", (_sha(token.encode()),)).fetchone()
        if not r:
            raise AuthError("unknown token")
        return r[0]

    def balance(self, acc: str) -> int:
        with self.lock:
            return self.db.execute("SELECT balance_uc FROM accounts WHERE id=?", (acc,)).fetchone()[0]

    def topup(self, acc: str, amount: int, memo: str = "top-up") -> int:
        with self.lock:
            self.db.execute("UPDATE accounts SET balance_uc=balance_uc+? WHERE id=?", (amount, acc)); self._entry(acc, "topup", amount, None, memo); self.db.commit()
            return self.balance(acc)

    def hold(self, acc: str, job: str, amount: int) -> None:
        with self.lock:
            if self.balance(acc) < amount:
                raise QuotaError(f"insufficient credits: need {amount} uc held for this job, balance {self.balance(acc)} uc")
            self.db.execute("UPDATE accounts SET balance_uc=balance_uc-? WHERE id=?", (amount, acc)); self._entry(acc, "hold", -amount, job, "reserved at submission"); self.db.commit()

    def settle(self, acc: str, job: str, held: int, cost: int) -> Tuple[int, int]:
        """Release the hold and charge `cost`; returns (charged, unbilled).  A cost above hold + balance is charged only up to what the account has."""
        with self.lock:
            self.db.execute("UPDATE accounts SET balance_uc=balance_uc+? WHERE id=?", (held, acc)); self._entry(acc, "release", held, job, "hold released")
            charged = min(cost, self.balance(acc))
            self.db.execute("UPDATE accounts SET balance_uc=balance_uc-? WHERE id=?", (charged, acc)); self._entry(acc, "charge", -charged, job, "metered usage")
            self.db.commit()
            return charged, cost - charged

    def entries(self, acc: str, limit: int = 50) -> List[dict]:
        with self.lock:
            rows = self.db.execute("SELECT ts,kind,amount_uc,job,memo,balance_after_uc FROM ledger WHERE account=? ORDER BY id DESC LIMIT ?", (acc, limit)).fetchall()
        return [dict(zip(("ts", "kind", "amount_uc", "job", "memo", "balance_after_uc"), r)) for r in rows]


def cost_of(gates: float, cpu_s: float, peak_mb: float, wall_s: float, pricing: Dict = PRICING) -> Dict[str, int]:
    lines = {"base": pricing["base_uc"], "gates": int(round(gates / 1e6 * pricing["per_mgate_uc"])), "cpu": int(round(cpu_s * pricing["per_cpu_s_uc"])),
             "memory": int(round(peak_mb / 1024.0 * wall_s * pricing["per_gb_s_uc"]))}
    lines["total"] = sum(lines.values())
    return lines


class JobManager:
    def __init__(self, workdir: str, ledger: Ledger, max_parallel: int = 2, pricing: Optional[Dict] = None, receipt_key: Optional[bytes] = None, job_timeout_s: float = 3600.0):
        self.workdir, self.ledger, self.pricing = workdir, ledger, dict(pricing or PRICING)
        self.receipt_key = receipt_key or os.environ.get("EVOHDL_RECEIPT_KEY", "dev-receipt-key").encode()
        self.job_timeout_s = job_timeout_s
        os.makedirs(workdir, exist_ok=True)
        self.q: "queue.Queue[str]" = queue.Queue(); self.threads = []
        for _ in range(max_parallel):
            t = threading.Thread(target=self._loop, daemon=True); t.start(); self.threads.append(t)

    # ------------------------------------------------------------------ submission
    def estimate_hold(self, spec: dict) -> int:
        p = self.pricing
        if spec["type"] == "bench":
            g = float(spec.get("gates", 1e6)); workers = int(spec.get("workers", 2))
            return p["base_uc"] + int(g / 1e6 * p["per_mgate_uc"] * 1.5) + int((20 + g / 1e6 * 1.5) * p["per_cpu_s_uc"] * max(1, workers) * 0.5) + 50_000
        size = len(spec.get("verilog", "")) + len(json.dumps(spec.get("yosys_json", "")))
        return p["base_uc"] + 100_000 + size * 20

    def submit(self, acc: str, spec: dict) -> str:
        spec = dict(spec)
        if spec.get("type") not in JOB_TYPES:
            raise ValueError(f"type must be one of {JOB_TYPES}")
        if spec.get("target", "Balanced") not in TARGETS:
            raise ValueError(f"target must be one of {TARGETS}")
        spec.setdefault("target", "Balanced")
        if spec["type"] == "rtl" and not (spec.get("verilog") and spec.get("top")):
            raise ValueError("rtl jobs need 'verilog' and 'top'")
        if spec["type"] == "yosys_json" and not (spec.get("yosys_json") and spec.get("top")):
            raise ValueError("yosys_json jobs need 'yosys_json' and 'top'")
        if spec["type"] == "bench":
            spec["gates"] = float(spec.get("gates", 1e6))
            if not 1e4 <= spec["gates"] <= 2e9:
                raise ValueError("bench 'gates' must be 1e4 .. 2e9")
        jid = "job_" + uuid.uuid4().hex[:12]; hold = self.estimate_hold(spec)
        self.ledger.hold(acc, jid, hold)
        d = os.path.join(self.workdir, jid); os.makedirs(d)
        with open(os.path.join(d, "job.json"), "w") as f:
            json.dump(spec, f)
        with self.ledger.lock:
            self.ledger.db.execute("INSERT INTO jobs(id,account,type,target,name,status,created,held_uc) VALUES(?,?,?,?,?,?,?,?)",
                                   (jid, acc, spec["type"], spec["target"], spec.get("name", spec.get("top", jid)), "queued", time.time(), hold)); self.ledger.db.commit()
        self._write_progress(jid, {"phase": "queued", "done": 0, "total": 1})
        self.q.put(jid)
        return jid

    # ------------------------------------------------------------------ worker loop
    def _write_progress(self, jid: str, p: dict):
        d = os.path.join(self.workdir, jid)
        tmp = os.path.join(d, "progress.json.tmp")
        with open(tmp, "w") as f:
            json.dump({**p, "ts": time.time()}, f)
        os.replace(tmp, os.path.join(d, "progress.json"))

    def _loop(self):
        while True:
            jid = self.q.get()
            try:
                self._run(jid)
            except Exception as e:                                # never let one job kill the worker thread
                self._fail(jid, f"internal error: {e!r}")

    def _set(self, jid: str, **kw):
        with self.ledger.lock:
            sets = ",".join(f"{k}=?" for k in kw)
            self.ledger.db.execute(f"UPDATE jobs SET {sets} WHERE id=?", (*kw.values(), jid)); self.ledger.db.commit()

    def _row(self, jid: str) -> dict:
        with self.ledger.lock:
            cur = self.ledger.db.execute("SELECT * FROM jobs WHERE id=?", (jid,)); r = cur.fetchone(); cols = [c[0] for c in cur.description]
        return dict(zip(cols, r)) if r else {}

    def _fail(self, jid: str, msg: str):
        row = self._row(jid)
        self._set(jid, status="failed", finished=time.time(), error=msg)
        if row:
            self.ledger.settle(row["account"], jid, row["held_uc"], 0)               # failed jobs cost nothing (hold fully released)
        self._write_progress(jid, {"phase": "failed", "error": msg})

    def _run(self, jid: str):
        row = self._row(jid); d = os.path.join(self.workdir, jid); t0 = time.time()
        self._set(jid, status="running", started=t0)
        env = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
        p = subprocess.Popen([sys.executable, "-m", "cloud.job_runner", d], cwd=ROOT, env=env, stdout=open(os.path.join(d, "runner.log"), "w"), stderr=subprocess.STDOUT)
        deadline = t0 + self.job_timeout_s; status = None; ru = None
        while True:
            pid, st, ru = os.wait4(p.pid, os.WNOHANG)
            if pid:
                status = st; break
            if time.time() > deadline:
                p.kill(); pid, status, ru = os.wait4(p.pid, 0); self._fail(jid, "job exceeded the time limit"); return
            time.sleep(0.1)
        p.returncode = 0 if os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0 else 1
        wall = time.time() - t0
        res_path = os.path.join(d, "result.json")
        if p.returncode != 0 or not os.path.exists(res_path):
            tail = open(os.path.join(d, "runner.log")).read()[-600:]
            self._fail(jid, "job failed: " + tail.strip().splitlines()[-1] if tail.strip() else "job failed"); return
        res = json.load(open(res_path))
        cpu_s = ru.ru_utime + ru.ru_stime
        peak_mb = max(ru.ru_maxrss / 1024.0, float(res.get("cluster_peak_ram_mb", 0.0)))      # ru_maxrss is KB on Linux
        gates = float(res["gates"])
        lines = cost_of(gates, cpu_s, peak_mb, wall, self.pricing)
        charged, unbilled = self.ledger.settle(row["account"], jid, row["held_uc"], lines["total"])
        self._receipt(jid, row, res, cpu_s, peak_mb, wall, lines, charged, unbilled)       # receipt first: a job is only "done" once every deliverable exists
        self._set(jid, status="done", finished=time.time(), gates=gates, cpu_s=cpu_s, peak_mb=peak_mb, wall_s=wall, cost_uc=charged)
        self._write_progress(jid, {"phase": "done", "done": 1, "total": 1})

    def _receipt(self, jid, row, res, cpu_s, peak_mb, wall, lines, charged, unbilled):
        d = os.path.join(self.workdir, jid)
        arts = {n: _sha(open(os.path.join(d, n), "rb").read()) for n in ARTIFACTS[:3] if os.path.exists(os.path.join(d, n))}
        bal_after = self.ledger.balance(row["account"])
        rec = {"receipt_version": 1, "job": jid, "account": row["account"], "type": row["type"], "target": row["target"], "design": row["name"], "issued": time.time(),
               "metered": {"gates_processed": res["gates"], "cpu_seconds": round(cpu_s, 3), "peak_ram_mb": round(peak_mb, 1), "wall_seconds": round(wall, 3),
                           "gb_seconds": round(peak_mb / 1024.0 * wall, 4)},
               "pricing": self.pricing,
               "line_items": [{"item": "base fee", "quantity": 1, "unit_price_uc": self.pricing["base_uc"], "amount_uc": lines["base"]},
                              {"item": "gates processed", "quantity": res["gates"] / 1e6, "unit": "Mgate", "unit_price_uc": self.pricing["per_mgate_uc"], "amount_uc": lines["gates"]},
                              {"item": "CPU time", "quantity": round(cpu_s, 3), "unit": "cpu-s", "unit_price_uc": self.pricing["per_cpu_s_uc"], "amount_uc": lines["cpu"]},
                              {"item": "peak RAM x wall time", "quantity": round(peak_mb / 1024.0 * wall, 4), "unit": "GB-s", "unit_price_uc": self.pricing["per_gb_s_uc"], "amount_uc": lines["memory"]}],
               "total_uc": lines["total"], "charged_uc": charged, "unbilled_uc": unbilled, "total_credits": lines["total"] / UC, "balance_after_uc": bal_after,
               "artifacts_sha256": arts, "lec_status": res.get("lec_status")}
        body = json.dumps(rec, sort_keys=True, separators=(",", ":")).encode()
        rec["signature_hmac_sha256"] = hmac.new(self.receipt_key, body, hashlib.sha256).hexdigest()
        with open(os.path.join(d, "receipt.json"), "w") as f:
            json.dump(rec, f, indent=1, sort_keys=True)
        txt = [f"EvoHDL usage receipt  {jid}", f"account {row['account']}   design {row['name']}   target {row['target']}", "-" * 72]
        for li in rec["line_items"]:
            txt.append(f"{li['item']:<24}{li['quantity']:>14,.4f} {li.get('unit', ''):<7}x {li['unit_price_uc']:>8,} uc = {li['amount_uc']:>12,} uc")
        txt += ["-" * 72, f"TOTAL {lines['total']:,} uc  ({lines['total'] / UC:.6f} credits)   charged {charged:,} uc   unbilled {unbilled:,} uc", f"balance after: {bal_after:,} uc",
                f"peak RAM {peak_mb:.1f} MB   wall {wall:.2f} s   cpu {cpu_s:.2f} s   gates {res['gates']:,.0f}   LEC: {res.get('lec_status')}", "artifact SHA-256:"]
        txt += [f"  {n}  {h}" for n, h in arts.items()] + [f"signature (HMAC-SHA256): {rec['signature_hmac_sha256']}"]
        with open(os.path.join(d, "receipt.txt"), "w") as f:
            f.write("\n".join(txt) + "\n")

    def verify_receipt(self, rec: dict) -> bool:
        r = dict(rec); sig = r.pop("signature_hmac_sha256", "")
        body = json.dumps(r, sort_keys=True, separators=(",", ":")).encode()
        return hmac.compare_digest(sig, hmac.new(self.receipt_key, body, hashlib.sha256).hexdigest())

    # ------------------------------------------------------------------ queries
    def status(self, acc: str, jid: str) -> dict:
        row = self._row(jid)
        if not row or row["account"] != acc:
            raise KeyError(jid)
        d = os.path.join(self.workdir, jid); prog = {}
        try:
            prog = json.load(open(os.path.join(d, "progress.json")))
        except (OSError, ValueError):
            pass
        out = {k: row[k] for k in ("id", "type", "target", "name", "status", "created", "started", "finished", "gates", "cpu_s", "peak_mb", "wall_s", "cost_uc", "error")}
        out["progress"] = prog
        out["artifacts"] = [n for n in ARTIFACTS if os.path.exists(os.path.join(d, n))] if row["status"] == "done" else []
        if row["status"] == "done":
            try:
                out["summary"] = json.load(open(os.path.join(d, "ppa_report.json"))).get("summary", {})
            except (OSError, ValueError):
                pass
        return out

    def list_jobs(self, acc: str, limit: int = 30) -> List[dict]:
        with self.ledger.lock:
            ids = [r[0] for r in self.ledger.db.execute("SELECT id FROM jobs WHERE account=? ORDER BY created DESC LIMIT ?", (acc, limit)).fetchall()]
        return [self.status(acc, i) for i in ids]

    def artifact_path(self, acc: str, jid: str, name: str) -> str:
        row = self._row(jid)
        if not row or row["account"] != acc or name not in ARTIFACTS + ["progress.json", "runner.log"]:
            raise KeyError(name)
        p = os.path.join(self.workdir, jid, name)
        if not os.path.exists(p):
            raise KeyError(name)
        return p
