from __future__ import annotations
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from arq.connections import RedisSettings, create_pool

from .config import settings
from .db_unified import init_db_unified
from . import storage
from .api import api_router
from .monitoring.metrics import render_prometheus


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    init_db_unified()
    storage.ensure_storage_layout()
    app.state.redis = await create_pool(RedisSettings.from_dsn(settings.redis_url))
    yield
    # Shutdown
    redis = app.state.redis
    if redis:
        await redis.close()



app = FastAPI(title="Bunivera API", version="1.0.0", lifespan=lifespan)


@app.middleware("http")
async def customer_mode_guard(request: Request, call_next):
    """Never expose unscoped legacy APIs when customer knowledge is enabled."""
    if settings.customer_mode:
        path = request.url.path
        if path in {"/docs", "/redoc", "/openapi.json", "/metrics"}:
            return JSONResponse({"detail": "Unavailable in customer mode"}, status_code=404)
        if path.startswith("/api/v1/") and not path.startswith("/api/v1/customer-knowledge/"):
            return JSONResponse({"detail": "Legacy global API unavailable in customer mode"}, status_code=404)
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.customer_ui_origins) if settings.customer_mode else [
        "http://127.0.0.1:38502",
        "http://localhost:38502",
        "http://127.0.0.1:8001",
        "http://localhost:8001",
        "http://127.0.0.1:8502",
        "http://localhost:8502",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router, prefix="/api/v1")


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/metrics")
async def metrics() -> Response:
    return Response(render_prometheus(), media_type="text/plain; version=0.0.4")
