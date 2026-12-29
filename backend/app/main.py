"""Main FastAPI application for homelab backup system."""

import asyncio
import base64
import logging
from contextlib import asynccontextmanager
from importlib.metadata import version as installed_package_version
from pathlib import Path
from typing import AsyncGenerator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError

import app.core.db as db_mod
from app.core import capture
from app.core.access import AccessMiddleware
from app.core.db import bootstrap_db, get_engine, get_session, init_db
from app.core.logging import setup_logging
from app.core.profiles import ProfileError
from app.core.scheduler import get_scheduler, schedule_jobs_on_startup
from app.services.jobs import PilotConflict


async def observe_storage() -> None:
    from app.services.storage import run_observer

    await run_observer()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan manager."""
    # Startup
    setup_logging()
    logger = logging.getLogger(__name__)
    logger.info("App startup | configuring DB and scheduler")
    init_db()
    bootstrap_db()

    scheduler = get_scheduler()
    # Schedule enabled jobs from DB before starting scheduler
    # Prefer FastAPI dependency override for DB if present (used by tests)
    override = app.dependency_overrides.get(get_session)  # type: ignore[attr-defined]
    if override is not None:
        db = next(override())
        try:
            schedule_jobs_on_startup(scheduler, db)
        finally:
            db.close()
    else:
        # Ensure engine/session are initialized and use real DB
        get_engine()
        session_factory = db_mod.SessionLocal
        assert session_factory is not None
        db_session = session_factory()
        try:
            schedule_jobs_on_startup(scheduler, db_session)
        finally:
            db_session.close()
    capture.start_captures()
    scheduler.start()
    logger.info("APScheduler started with Asia/Singapore timezone and jobs scheduled")

    observer = asyncio.create_task(observe_storage(), name="storage-observer")
    try:
        yield
    finally:
        capture.close_dispatch()
        observer.cancel()
        try:
            await asyncio.to_thread(capture.stop_captures)
        finally:
            await asyncio.gather(observer, return_exceptions=True)
            scheduler.shutdown()
        logger.info("APScheduler shutdown")


app = FastAPI(
    title="Homelab Backup API",
    description="Backup system with plugin architecture",
    version=installed_package_version("homelab-backup"),
    docs_url=None,
    redoc_url="/api/redoc",
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)

app.add_middleware(AccessMiddleware)

# Mount backend static dir for assets like favicon
_static_dir = Path(__file__).resolve().parent / "static"
if _static_dir.exists():
    app.mount("/static", StaticFiles(directory=_static_dir), name="static")

# Include routers
from app.api import (
    backups,
    groups,
    health,
    jobs,
    maintenance,
    metrics,
    plugins,
    protection,
    runs,
    settings,
    tags,
    targets,
)

# Mount health endpoints unversioned for infra probes (/health, /ready)
app.include_router(health.router)

# Mount application APIs under versioned prefix
app.include_router(targets.router, prefix="/api/v1")
app.include_router(jobs.router, prefix="/api/v1")
app.include_router(runs.router, prefix="/api/v1")
app.include_router(plugins.router, prefix="/api/v1")
app.include_router(tags.router, prefix="/api/v1")
app.include_router(groups.router, prefix="/api/v1")
app.include_router(backups.router, prefix="/api/v1")
app.include_router(settings.router, prefix="/api/v1")
app.include_router(maintenance.router, prefix="/api/v1")
app.include_router(protection.router, prefix="/api/v1")

# Prometheus metrics (unversioned)
app.include_router(metrics.router)


@app.get("/")
async def root() -> RedirectResponse:
    """Redirect root to Swagger UI."""
    return RedirectResponse(url="/api/docs")


# Custom Swagger UI with favicon pointing to /favicon.ico (served by the frontend/public)
from fastapi.openapi.docs import get_swagger_ui_html  # noqa: E402


@app.get("/api/docs", include_in_schema=False)
async def custom_swagger_ui_html() -> HTMLResponse:
    return get_swagger_ui_html(
        openapi_url=app.openapi_url or "/api/openapi.json",
        title=f"{app.title} — Docs",
        swagger_favicon_url="/static/favicon.ico",
    )


# Serve /favicon.ico for Swagger and other clients
@app.get("/favicon.ico", include_in_schema=False)
async def serve_favicon() -> Response:
    # Prefer dev path (monorepo), then packaged static path
    candidates = [
        Path(__file__).resolve().parents[2] / "frontend" / "public" / "favicon.ico",
        Path(__file__).resolve().parent / "static" / "favicon.ico",
    ]
    for p in candidates:
        if p.exists():
            return FileResponse(p, media_type="image/x-icon")
    # Tiny 16x16 fallback ICO (green square) encoded inline
    fallback_b64 = (
        "AAABAAEAEBAAAAEAIABoBAAAFgAAACgAAAAQAAAAIAAAAAEAGAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        "AAAAAAAAAAAAAAAAAP///wD///8A////AP///wD///8A////AP///wD///8A////AP///wD///8A"
        "////AP///wD///8A////AP///wD///8A////AP///wD///8A////AP///wD///8A////AP///wD/"
        "//8A////AP///wD///8A////AP///wD///8A////AP///wD///8A////AP///wD///8A////AP//"
        "/wD///8A////AP///wD///8A////AP///wD///8A////AP///wD///8A////AP///wD///8A////"
        "AP///wD///8A////AP///wD///8A"
    )
    try:
        data = base64.b64decode(fallback_b64)
    except Exception:
        data = b""  # should not happen
    return Response(content=data, media_type="image/x-icon")


# Readiness is provided via health router as /ready


# Global exception handlers
@app.exception_handler(PilotConflict)
async def invalid_pilot_job(_request: Request, exc: PilotConflict) -> JSONResponse:
    return JSONResponse(
        status_code=409, content={"detail": "Pilot requires its dedicated job and target"}
    )


@app.exception_handler(IntegrityError)
async def handle_integrity_error(_request: Request, exc: IntegrityError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": "Conflicting record"})


@app.exception_handler(ProfileError)
async def invalid_profile(_request: Request, exc: ProfileError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, exc: RequestValidationError) -> JSONResponse:
    # FastAPI's default error detail includes the rejected input.
    return JSONResponse(status_code=422, content={"detail": "Invalid request fields"})


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8080)
