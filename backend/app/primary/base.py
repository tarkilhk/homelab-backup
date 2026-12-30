"""Worker-local recipe contract. The cut is evidence from the source."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

from .sidecar import Sidecar

ConsistencyMethod = Literal["writer_barrier", "online_dump"]


def _utc(value: datetime) -> datetime:
    if value.utcoffset() != timedelta(0):
        raise ValueError("Expected a UTC instant")
    return value


class PluginResult(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    artifact_path: Path
    cut_time: datetime
    consistency_method: ConsistencyMethod
    sidecar: Sidecar

    _cut_is_utc = field_validator("cut_time")(_utc)

    @field_validator("artifact_path")
    @classmethod
    def absolute_artifact(cls, value: Path) -> Path:
        if not value.is_absolute() or ".." in value.parts:
            raise ValueError("Expected an absolute staging path")
        return value

    def require_interval(self, started_at: datetime, ended_at: datetime) -> None:
        if not _utc(started_at) <= self.cut_time <= _utc(ended_at):
            raise ValueError("Cut outside capture interval")
