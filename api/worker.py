"""Celery worker: `celery -A api.worker worker --loglevel=info`. Runs on any host that can reach the Redis broker."""
import os

from celery import Celery

from api.core import run_task

URL = os.environ.get("EVOHDL_REDIS_URL", "redis://localhost:6379/0")
app = Celery("evohdl", broker=URL, backend=URL)
app.conf.update(task_serializer="json", result_serializer="json", accept_content=["json"], task_track_started=True,
                task_acks_late=True, worker_prefetch_multiplier=1, task_time_limit=900, result_expires=24 * 3600)


@app.task(name="evohdl.run")
def run(kind: str, kwargs: dict) -> dict:
    return run_task(kind, kwargs)
