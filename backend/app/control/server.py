"""Central service-first FastAPI server.

Holds desired schedules, worker inventory, and reported results only.
Never opens source data, holds repository keys, runs backup timers, or restores.
"""

from __future__ import annotations

from datetime import datetime
from importlib.metadata import version as installed_package_version
from pathlib import Path
from typing import Any, Callable

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.notifier import send_failure_email

from .access import ControlAccessMiddleware
from .catalog import (
    CatalogConflict,
    CatalogNotFound,
    CatalogValidationError,
    ServerCatalog,
)
from .schemas import (
    ActivityResponse,
    AttemptView,
    ServiceCreateRequest,
    ServiceDetailResponse,
    ServicesOverviewResponse,
    ServiceSummaryView,
    ServiceUpdateRequest,
    SettingsOverviewResponse,
    WorkerSyncRequest,
    WorkerSyncResponse,
    utc_now,
)


def create_server_app(
    db_path: Path,
    *,
    worker_offline_seconds: int = 90,
    clock: Callable[[], datetime] = utc_now,
    failure_notifier: Callable[[str, str], None] = send_failure_email,
) -> FastAPI:
    catalog = ServerCatalog(
        db_path,
        worker_offline_seconds=worker_offline_seconds,
        clock=clock,
        failure_notifier=failure_notifier,
    )

    app = FastAPI(
        title="Homelab Backup Control Server",
        version=installed_package_version("homelab-backup"),
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.catalog = catalog
    app.add_middleware(ControlAccessMiddleware)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready")
    async def ready() -> dict[str, str]:
        # Confirm catalog readability.
        catalog.catalog_id()
        return {"status": "ready"}

    @app.get("/api/v1/session")
    async def get_session_info(request: Request) -> dict[str, str]:
        return {
            "actor": str(request.state.actor),
            "role": str(request.state.role),
        }

    @app.post("/api/v1/worker/sync", response_model=WorkerSyncResponse)
    async def worker_sync(
        payload: WorkerSyncRequest,
        request: Request,
        background_tasks: BackgroundTasks,
    ) -> WorkerSyncResponse:
        worker_id = str(request.state.worker_id)
        response, notifications = catalog.worker_sync_with_notifications(worker_id, payload)
        # Dispatch SMTP failure emails off the request path so slow SMTP never stalls the event loop.
        for subject, body in notifications:
            background_tasks.add_task(failure_notifier, subject, body)
        return response

    @app.get("/api/v1/services", response_model=ServicesOverviewResponse)
    async def list_services() -> ServicesOverviewResponse:
        return catalog.list_overview()

    @app.post("/api/v1/services", response_model=ServiceSummaryView, status_code=201)
    async def create_service(payload: ServiceCreateRequest) -> ServiceSummaryView:
        return catalog.create_service(payload)

    @app.get("/api/v1/services/{service_id}", response_model=ServiceDetailResponse)
    async def get_service(service_id: str) -> ServiceDetailResponse:
        return catalog.get_service_detail(service_id)

    @app.patch("/api/v1/services/{service_id}", response_model=ServiceSummaryView)
    async def update_service(service_id: str, payload: ServiceUpdateRequest) -> ServiceSummaryView:
        return catalog.update_service(service_id, payload)

    @app.post("/api/v1/services/{service_id}/backup", response_model=AttemptView, status_code=202)
    async def request_backup(service_id: str) -> AttemptView:
        return catalog.enqueue_request(service_id, "backup")

    @app.post("/api/v1/services/{service_id}/probe", response_model=AttemptView, status_code=202)
    async def request_probe(service_id: str) -> AttemptView:
        return catalog.enqueue_request(service_id, "probe")

    @app.post("/api/v1/services/{service_id}/archive", response_model=ServiceSummaryView)
    async def archive_service(service_id: str) -> ServiceSummaryView:
        return catalog.archive_service(service_id)

    @app.get("/api/v1/activity", response_model=ActivityResponse)
    async def list_activity(
        service_id: str | None = None,
        worker_id: str | None = None,
        status: str | None = None,
        kind: str | None = None,
        include_archived: bool = True,
        limit: int = 100,
    ) -> ActivityResponse:
        return catalog.list_activity(
            service_id=service_id,
            worker_id=worker_id,
            status=status,
            kind=kind,
            include_archived=include_archived,
            limit=limit,
        )

    @app.get("/api/v1/settings", response_model=SettingsOverviewResponse)
    async def get_settings() -> SettingsOverviewResponse:
        return catalog.get_settings_overview()

    @app.exception_handler(CatalogConflict)
    async def handle_conflict(_request: Request, exc: CatalogConflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(CatalogValidationError)
    async def handle_validation(_request: Request, exc: CatalogValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(CatalogNotFound)
    async def handle_not_found(_request: Request, exc: CatalogNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(RequestValidationError)
    async def handle_request_validation(
        _request: Request, _exc: RequestValidationError
    ) -> JSONResponse:
        # Never echo rejected inputs back to clients.
        return JSONResponse(status_code=422, content={"detail": "Invalid request fields"})

    return app


def get_catalog(app: FastAPI) -> ServerCatalog:
    catalog: Any = app.state.catalog
    assert isinstance(catalog, ServerCatalog)
    return catalog
