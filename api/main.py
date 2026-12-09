"""FastAPI front end:  uvicorn api.main:app --host 127.0.0.1 --port 8000

POST /optimize, GET /status/{job_id}, POST /verify. If EVOHDL_API_TOKEN is set, send it as `X-API-Token`.
"""
import hmac
import os
from contextlib import asynccontextmanager
from typing import Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from api.backend import Busy, make_backend
from api.core import MAX_BYTES, BadInput, validate

state = {}


@asynccontextmanager
async def lifespan(_app):
    state["backend"] = make_backend()
    yield
    state.pop("backend").close()


app = FastAPI(title="EvoHDL optimisation service", lifespan=lifespan)


def auth(x_api_token: Optional[str] = Header(default=None)):
    want = os.environ.get("EVOHDL_API_TOKEN")
    if want and not hmac.compare_digest((x_api_token or "").encode(), want.encode()):
        raise HTTPException(401, "bad or missing API token")


class OptimizeRequest(BaseModel):
    netlist: str = Field(max_length=MAX_BYTES)
    top: str
    format: Literal["verilog", "blif"] = "verilog"
    effort: int = Field(2, ge=0, le=3)
    period_ns: float = Field(10.0, gt=0, le=1e6)


class VerifyRequest(BaseModel):
    golden: str = Field(max_length=MAX_BYTES)
    candidate: str = Field(max_length=MAX_BYTES)
    top: str
    format: Literal["verilog", "blif"] = "verilog"


def _submit(kind: str, kwargs: dict, texts) -> str:
    try:
        for t in texts:
            validate(t, kwargs["top"], kwargs["fmt"])
        return state["backend"].submit(kind, kwargs)
    except BadInput as e:
        raise HTTPException(422, str(e))
    except Busy as e:
        raise HTTPException(429, str(e))


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/optimize", status_code=202, dependencies=[Depends(auth)])
def optimize(r: OptimizeRequest):
    kw = {"netlist": r.netlist, "top": r.top, "fmt": r.format, "effort": r.effort, "period_ns": r.period_ns}
    return {"job_id": _submit("optimize", kw, [r.netlist])}


@app.get("/status/{job_id}", dependencies=[Depends(auth)])
def status(job_id: str):
    s = state["backend"].status(job_id)
    if s is None:
        raise HTTPException(404, "unknown job id")
    return s


@app.post("/verify", dependencies=[Depends(auth)])
def verify(r: VerifyRequest):
    kw = {"golden": r.golden, "candidate": r.candidate, "top": r.top, "fmt": r.format}
    job_id = _submit("verify", kw, [r.golden, r.candidate])
    s = state["backend"].wait(job_id, 300)
    if s["status"] == "failed":
        raise HTTPException(500, s["error"])
    if s["status"] != "done":
        return {"job_id": job_id, "status": s["status"]}          # still running: poll /status/{job_id}
    return s["result"]
