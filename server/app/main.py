"""FastAPI application for Unpack: session observability API, health checks, and SPA dashboard."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from .config import require_valid_settings, settings
from .db import get_engine, session_scope, side_engine
from .errors import ApiError, api_error_handler, error_body
from .routers import auth, devices, ingest, public, repos, sessions, setup, teams

CSP = (
    "default-src 'self'; "
    "img-src 'self' https://avatars.githubusercontent.com data:; "
    "style-src 'self' 'unsafe-inline'; "
    "worker-src 'self' blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    f"object-src 'none'; base-uri 'none'; form-action 'self' {settings.GITHUB_WEB_URL}; frame-ancestors 'none'"
)


LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    require_valid_settings()
    get_engine()
    yield
    await get_engine().dispose()
    await side_engine().dispose()


app = FastAPI(
    title="Unpack API",
    version="0.4.0",
    description="Session observability and continuous improvement for AI coding agents",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.add_exception_handler(ApiError, api_error_handler)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    first = exc.errors()[0]  # the message names the field, never its value
    where = ".".join(str(p) for p in first.get("loc", ()) if p not in ("query", "body", "path"))
    return JSONResponse(status_code=400, content=error_body("invalid_payload", f"{where}: {first.get('msg')}"))


@app.middleware("http")
async def headers(request: Request, call_next):
    if settings.is_local and request.url.hostname not in LOCAL_HOSTS:
        # A local server may sign everyone in. Without this, a website could point its own name at this computer and use it.
        return JSONResponse(error_body("wrong_host", f"open {settings.UNPACK_BASE_URL} instead"), status_code=400)
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
    response = await call_next(request)
    response.headers["X-Request-Id"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = CSP
    response.headers["Referrer-Policy"] = "same-origin"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


for module in (auth, setup, devices, ingest, sessions, teams, repos, public):
    app.include_router(module.router)


@app.get("/healthz")
async def healthz() -> dict[str, bool]:
    return {"ok": True}


@app.get("/readyz")
async def readyz() -> JSONResponse:
    result: dict[str, object] = {}
    failing = False
    try:
        async with session_scope() as session:
            await session.execute(text("SELECT 1"))
        result["postgres"] = "ok"
    except Exception:
        result["postgres"] = "failing"
        failing = True
    try:
        async with session_scope() as session:
            beat = (await session.execute(text("SELECT max(beat_at) FROM worker_heartbeat"))).scalar_one_or_none()
        age = (datetime.now(UTC) - beat).total_seconds() if beat else None
        result["worker_heartbeat_age_s"] = int(age) if age is not None else None
        result["worker"] = "ok" if age is not None and age < 60 else "failing"
        if result["worker"] == "failing":
            failing = True
    except Exception:
        result["worker"] = "failing"
        failing = True
    return JSONResponse(result, status_code=503 if failing else 200)


DIST_DIR = Path(__file__).resolve().parents[2] / "web" / "dist"
STATIC_DIR = DIST_DIR / "assets"
if STATIC_DIR.is_dir():
    app.mount("/assets", StaticFiles(directory=str(STATIC_DIR)), name="assets")


@app.get("/")
@app.get("/{path:path}")
async def website(path: str = ""):
    """Every page of the website is the same file; the browser picks the page."""
    if path.startswith(("api/", "auth/", "assets/", "cli/")):
        raise ApiError(404, "not_found", "no such address")
    if path == "theme.js" and (DIST_DIR / path).is_file():
        return FileResponse(DIST_DIR / path)
    index = DIST_DIR / "index.html"
    if index.is_file():
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
    return JSONResponse({"ok": True, "message": "Unpack API is running. Build web/dist to serve the website."})
