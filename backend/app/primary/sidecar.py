"""Portable evidence for one component. Authority comes from the protected manifest."""

from __future__ import annotations

import re
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")


class Sidecar(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    capture_id: UUID
    source_id: UUID
    member_path: str
    size_bytes: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("member_path")
    @classmethod
    def canonical_member(cls, value: str) -> str:
        parts = value.split("/")
        if (
            len(parts) > 32
            or len(value) > 2048
            or any(not _COMPONENT.fullmatch(part) for part in parts)
            or any(part.endswith(".meta.json") for part in parts)
            or parts[0] == "manifest.json"
        ):
            raise ValueError("Expected a canonical relative artifact member")
        return value

    @property
    def metadata_path(self) -> str:
        return self.member_path + ".meta.json"
