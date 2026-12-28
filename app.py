"""A small HTTP boundary for the Redis quota experiment."""
import os
from contextlib import asynccontextmanager
from math import ceil
from typing import Annotated

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError

from limiter import SlidingWindow, connect

instance = os.getenv("INSTANCE", "local")
store = connect(os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"))
limiter = SlidingWindow(store, quota=5, window_ms=10_000)


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    store.close()


app = FastAPI(title="Shared quota demo", lifespan=lifespan)


@app.get("/ready")
def ready():
    try:
        store.ping()
    except RedisError:
        return JSONResponse({"ready": False}, status_code=503)
    return {"ready": True, "instance": instance}


@app.post("/check", responses={429: {"description": "Quota exhausted"},
                               503: {"description": "Quota store unavailable"}})
def check(x_client_id: Annotated[str, Header(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]):
    """Spend one slot. The caller controls the demo identity only for local testing."""
    headers = {"X-Instance": instance, "Cache-Control": "no-store"}
    try:
        result = limiter.check(x_client_id)
    except RedisError:
        return JSONResponse({"error": "quota store unavailable"}, 503, headers)

    if not result.allowed:
        headers["Retry-After"] = str(ceil(result.retry_ms / 1000))
    return JSONResponse(
        {"allowed": result.allowed, "remaining": result.remaining,
         "retry_ms": result.retry_ms},
        status_code=200 if result.allowed else 429,
        headers=headers,
    )
