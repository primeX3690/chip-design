"""Job backends: Celery + Redis when EVOHDL_REDIS_URL is set (multi-host), else local worker processes."""
from __future__ import annotations

import multiprocessing
import os
import threading
import uuid
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

from api.core import run_task

MAX_PENDING = 100
KEEP_DONE = 500


class Busy(RuntimeError):
    pass


class LocalBackend:
    """Single host, in-memory job table (lost on restart)."""

    def __init__(self, workers: int = 2):
        self.pool = ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"))
        self.jobs = {}
        self.lock = threading.Lock()

    def submit(self, kind: str, kwargs: dict) -> str:
        with self.lock:
            done = [k for k, f in self.jobs.items() if f.done()]
            if len(self.jobs) - len(done) >= MAX_PENDING:
                raise Busy("too many pending jobs")
            for k in done[:max(0, len(done) - KEEP_DONE)]:
                del self.jobs[k]
            job_id = uuid.uuid4().hex
            self.jobs[job_id] = self.pool.submit(run_task, kind, kwargs)
        return job_id

    def status(self, job_id: str):
        f = self.jobs.get(job_id)
        if f is None:
            return None
        if not f.done():
            return {"job_id": job_id, "status": "running" if f.running() else "queued"}
        if f.exception() is not None:
            return {"job_id": job_id, "status": "failed", "error": str(f.exception())[:500]}
        return {"job_id": job_id, "status": "done", "result": f.result()}

    def wait(self, job_id: str, timeout: float):
        try:
            self.jobs[job_id].exception(timeout=timeout)
        except FutureTimeout:
            pass
        return self.status(job_id)

    def close(self):
        self.pool.shutdown()


class CeleryBackend:
    TTL = 24 * 3600

    def __init__(self, url: str):
        import redis
        from api.worker import TASK_NAME, make_celery_app
        self.app = make_celery_app(url)
        self.task_name = TASK_NAME
        self.redis = redis.Redis.from_url(url)

    def submit(self, kind: str, kwargs: dict) -> str:
        if self.redis.llen("celery") >= MAX_PENDING:
            raise Busy("too many pending jobs")
        job_id = uuid.uuid4().hex
        self.redis.setex(f"evohdl:job:{job_id}", self.TTL, kind)     # lets us tell "unknown id" from "queued"
        self.app.send_task(self.task_name, args=[kind, kwargs], task_id=job_id)
        return job_id

    def status(self, job_id: str):
        if not self.redis.exists(f"evohdl:job:{job_id}"):
            return None
        r = self.app.AsyncResult(job_id)
        if r.successful():
            return {"job_id": job_id, "status": "done", "result": r.result}
        if r.failed():
            return {"job_id": job_id, "status": "failed", "error": str(r.result)[:500]}
        return {"job_id": job_id, "status": "running" if r.state == "STARTED" else "queued"}

    def wait(self, job_id: str, timeout: float):
        from celery.exceptions import TimeoutError as CeleryTimeout
        try:
            self.app.AsyncResult(job_id).get(timeout=timeout, propagate=False)
        except CeleryTimeout:
            pass
        return self.status(job_id)

    def close(self):
        self.redis.close()
        self.app.close()


def make_backend():
    url = os.environ.get("EVOHDL_REDIS_URL")
    return CeleryBackend(url) if url else LocalBackend(int(os.environ.get("EVOHDL_LOCAL_WORKERS", "2")))
