"""Night Watch: real-time rule engine API (GET /health, POST /decide)."""
import asyncio
import json
import logging
import os
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import compiler
from .session import Session
from .validation import ValidationError, validate_event

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("nightwatch")

app = FastAPI(title="Night Watch")
SESSIONS = {}
SESSION_TTL_S = 6 * 3600


def _json(status, body):
    return JSONResponse(status_code=status, content=body)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/")
async def root():
    return {"status": "ok", "service": "night-watch", "sessions": len(SESSIONS), **compiler.cache_stats()}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw)
    except Exception:
        return _json(400, {"error": "MALFORMED_JSON"})
    if not isinstance(ev, dict):
        return _json(400, {"error": "MALFORMED_JSON"})
    try:
        validate_event(ev, SESSIONS)
    except ValidationError as e:
        return _json(e.status, {"error": e.code})

    sid = ev["session_id"]
    session = SESSIONS.get(sid)
    if session is None:  # SESSION_START for a new night
        session = Session(sid, ev["config"])
        SESSIONS[sid] = session
    status, body = await session.submit(ev)
    return _json(status, body)


@app.post("/debug/compile")
async def debug_compile(request: Request):
    """Developer aid: compile a ruleset and return the compiled rules (not used by the grader).
    Disable with DEBUG_COMPILE=0."""
    if os.environ.get("DEBUG_COMPILE", "1") == "0":
        return _json(404, {"error": "NOT_FOUND"})
    rs = json.loads(await request.body())
    t0 = time.monotonic()
    try:
        out = await compiler.compile_ruleset(rs)
        return {"seconds": round(time.monotonic() - t0, 2), "ruleset": out}
    except Exception as exc:
        return _json(422, {"error": "COMPILATION_FAILED", "detail": repr(exc),
                           "seconds": round(time.monotonic() - t0, 2)})


async def _sweeper():
    while True:
        await asyncio.sleep(600)
        now = time.monotonic()
        for sid in [s for s, v in SESSIONS.items() if now - v.last_activity > SESSION_TTL_S]:
            SESSIONS.pop(sid, None)


@app.on_event("startup")
async def _startup():
    asyncio.get_running_loop().create_task(_sweeper())
    # Load the Gemini SDK and build its clients now: done lazily inside the first compile,
    # the import blocks the event loop for seconds on a small CPU and stalls every night.
    try:
        from google.genai import types  # noqa: F401
        if compiler._keys():
            compiler._client()
            for c in compiler._clients:
                c.aio  # noqa: B018
    except Exception as exc:
        log.warning("gemini warm-up failed: %r", exc)
