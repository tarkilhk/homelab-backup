"""Backups from disk API router."""

from fastapi import APIRouter, HTTPException, status

from app.schemas.backups import BackupFromDiskResponse
from app.services.backups_from_disk import scan_backups_in_subprocess

router = APIRouter(prefix="/backups", tags=["backups"])


@router.get("/from-disk", response_model=list[BackupFromDiskResponse])
def list_backups_from_disk() -> list[BackupFromDiskResponse]:
    """Scan the verified backup repository and return finalized backup artifacts found on disk."""
    try:
        backups = scan_backups_in_subprocess()
    except OSError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Backup repository is unavailable",
        ) from exc

    return [
        BackupFromDiskResponse(
            artifact_path=backup.artifact_path,
            target_slug=backup.target_slug,
            date=backup.date,
            plugin_name=backup.plugin_name,
            file_size=backup.file_size,
            modified_at=backup.modified_at,
            metadata_source=backup.metadata_source,
        )
        for backup in backups
    ]
