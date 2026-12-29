"""Health and readiness API router."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.db import get_session
from app.services.storage import effective_observation_status, load_observation

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict[str, str]:
    """Process liveness endpoint (independent of DB and backup storage)."""
    return {"status": "ok"}


@router.get("/ready")
def ready(db: Session = Depends(get_session)) -> JSONResponse:
    """API database readiness endpoint (independent of backup storage availability)."""
    try:
        db.execute(text("SELECT 1")).scalar_one()
    except (SQLAlchemyError, RuntimeError):
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "database": "unavailable"},
        )

    obs = load_observation()
    storage_status, fresh = effective_observation_status(obs)
    storage_summary: dict[str, Any] = {
        "status": storage_status,
        "identity_ok": bool(obs.repository_identity_ok) if obs is not None and fresh else False,
        "writable": bool(obs.writable) if obs is not None and fresh else False,
        "fresh": fresh,
        "observed_at": obs.observed_at.isoformat() if obs is not None else None,
        "heartbeat_at": obs.heartbeat_at.isoformat() if obs is not None else None,
    }
    return JSONResponse(
        status_code=200,
        content={
            "status": "ready",
            "database": "ok",
            "storage": storage_summary,
        },
    )
