"""Settings API router for global application configuration."""

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.db import get_session
from app.domain.enums import RunStatus
from app.models import MaintenanceRun as MaintenanceRunModel
from app.models import Settings as SettingsModel
from app.schemas import Settings, SettingsUpdate
from app.services import RetentionService
from app.services.maintenance import MaintenanceService
from app.services.retention import StalePreview

router = APIRouter(prefix="/settings", tags=["settings"])


def _get_or_create_settings(db: Session) -> SettingsModel:
    """Get the singleton settings row, creating it if needed."""
    settings = db.query(SettingsModel).filter(SettingsModel.id == 1).first()
    if settings is None:
        settings = SettingsModel(id=1)
        db.add(settings)
        db.commit()
        db.refresh(settings)
    return settings


@router.get("/", response_model=Settings)
def get_settings(db: Session = Depends(get_session)) -> SettingsModel:
    """Get global application settings including retention policy."""
    now = datetime.now(timezone.utc)
    return db.get(SettingsModel, 1) or SettingsModel(id=1, created_at=now, updated_at=now)


@router.put("/", response_model=Settings)
def update_settings(
    payload: SettingsUpdate,
    db: Session = Depends(get_session),
) -> SettingsModel:
    """Update global application settings."""
    settings = _get_or_create_settings(db)

    update_data = payload.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(settings, key, value)

    db.add(settings)
    db.commit()
    db.refresh(settings)
    return settings


@router.post("/retention/preview")
def preview_retention(
    job_id: int | None = None,
    target_id: int | None = None,
    db: Session = Depends(get_session),
) -> dict:
    """Preview what retention would delete for one pair or globally.

    Return candidate IDs, sizes and reasons without changing any file.
    """
    if (job_id is None) != (target_id is None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="job_id and target_id must be provided together",
        )

    svc = RetentionService(db)
    if job_id is None or target_id is None:
        return svc.apply_all(dry_run=True)
    return svc.preview(job_id, target_id)


class CleanupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_id: str = Field(min_length=1, max_length=64)


@router.post("/retention/run")
def run_retention_cleanup(
    request: CleanupRequest,
    job_id: int | None = None,
    target_id: int | None = None,
    db: Session = Depends(get_session),
) -> dict:
    """Redeem a single short-lived decision after checking current evidence."""
    if (job_id is None) != (target_id is None):
        raise HTTPException(status_code=422, detail="Supply both job and target")
    job = MaintenanceService(db).get_job_by_key("retention_cleanup_manual")
    svc = RetentionService(db)
    started = datetime.now(timezone.utc)
    try:
        if job is None:
            # Never remove a file if the ledger cannot record this operation.
            raise HTTPException(status_code=503, detail="Missing manual cleanup job")
        if job_id is None or target_id is None:
            result = svc.apply_all(preview_id=request.preview_id)
        else:
            result = svc.apply_for_job_target(job_id, target_id, preview_id=request.preview_id)
    except StalePreview:
        raise HTTPException(
            status_code=409, detail="Preview expired or changed. Review again."
        ) from None
    state = (
        RunStatus.FAILED
        if result["failed_count"]
        else (RunStatus.SKIPPED if result["suspension_reason"] else RunStatus.SUCCESS)
    )
    db.add(
        MaintenanceRunModel(
            maintenance_job_id=job.id,
            started_at=started,
            finished_at=datetime.now(timezone.utc),
            status=state.value,
            message=result["suspension_reason"],
            result_json=json.dumps(
                {
                    "targets_processed": result["targets_processed"],
                    "deleted_count": result["delete_count"],
                    "kept_count": result["keep_count"],
                    "failed_count": result["failed_count"],
                    "suspension_reason": result["suspension_reason"],
                }
            ),
        )
    )
    db.commit()
    return result
