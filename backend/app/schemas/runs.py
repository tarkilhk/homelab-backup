from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.enums import RunOperation, RunStatus, TargetRunOperation

if TYPE_CHECKING:
    from .jobs import Job


class RunBase(BaseModel):
    """Base schema for Run model."""

    job_id: Optional[int] = Field(
        None, description="ID of the associated job (null for restore operations)"
    )
    status: RunStatus = Field(..., description="Status of the run")
    operation: RunOperation = Field(
        default=RunOperation.BACKUP, description="Operation performed by the run"
    )
    message: Optional[str] = Field(None, description="Error message or success message")
    logs_text: Optional[str] = Field(None, description="Log output from the backup process")


class RunCreate(RunBase):
    """Schema for creating a new Run."""

    started_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc), description="Start timestamp"
    )


class RunUpdate(BaseModel):
    """Schema for updating a Run."""

    job_id: Optional[int] = Field(None, description="ID of the associated job")
    status: Optional[RunStatus] = Field(None, description="Status of the run")
    operation: Optional[RunOperation] = Field(None, description="Operation performed by the run")
    finished_at: Optional[datetime] = Field(None, description="Completion timestamp")
    message: Optional[str] = Field(None, description="Error message or success message")
    logs_text: Optional[str] = Field(None, description="Log output from the backup process")


class PublicDiagnostics(BaseModel):
    """Stored plugin diagnostics predate redaction and may contain secrets."""

    @field_validator("logs_text", "message", mode="before", check_fields=False)
    @classmethod
    def hide_private_diagnostics(cls, value: object) -> None:
        return None


class Run(RunBase, PublicDiagnostics):
    """Schema for Run responses."""

    id: int = Field(..., description="Unique identifier")
    started_at: datetime = Field(..., description="Start timestamp")
    finished_at: Optional[datetime] = Field(None, description="Completion timestamp")
    display_job_name: str = Field(..., description="Friendly job label for UI")
    display_tag_name: Optional[str] = Field(None, description="Friendly tag label for UI")

    model_config = ConfigDict(from_attributes=True)


class TargetRun(PublicDiagnostics):
    """Per-target execution details for a Run."""

    id: int
    run_id: int
    target_id: int
    started_at: datetime
    finished_at: Optional[datetime] = None
    status: str
    operation: TargetRunOperation = Field(
        default=TargetRunOperation.BACKUP, description="Operation performed for the target"
    )
    message: Optional[str] = None
    artifact_path: Optional[str] = None
    artifact_bytes: Optional[int] = None
    sha256: Optional[str] = None
    logs_text: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class RunWithJob(Run):
    """Schema for Run with related Job."""

    job: Optional["Job"] = Field(None, description="Associated job (null for restore operations)")
    target_runs: List[TargetRun] = Field(
        default_factory=list, description="Per-target execution results"
    )
