"""Single-source pilot. The release fixes the files and recovery software."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .restic import Store
from .sidecar import Sidecar

MAX_BYTES = 128 * 1024 * 1024
PATHS = ("data/database.sql", "data/private.bin", "data/public.bin", "data/inventory.json")
Digest = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)

    def encode(self) -> bytes:
        return json.dumps(
            self.model_dump(mode="json", exclude_none=True), sort_keys=True, separators=(",", ":")
        ).encode()

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.encode()).hexdigest()


class Plan(Contract):
    source_id: UUID
    software: tuple[Digest, Digest, Digest]
    key_versions: tuple[str]


class Manifest(Plan):
    recipe: Literal["billing-v1"] = "billing-v1"
    capture_id: UUID
    started_at: datetime
    cut_time: datetime
    ended_at: datetime
    consistency: Literal["writer_barrier"] = "writer_barrier"
    members: tuple[Sidecar, ...]

    @model_validator(mode="after")
    def validate_cut(self) -> Manifest:
        if (
            any(
                t.utcoffset() != timedelta(0)
                for t in (self.started_at, self.cut_time, self.ended_at)
            )
            or not self.started_at <= self.cut_time <= self.ended_at
            or tuple(m.member_path for m in self.members) != PATHS
            or sum(m.size_bytes for m in self.members) > MAX_BYTES
            or any(
                m.capture_id != self.capture_id or m.source_id != self.source_id
                for m in self.members
            )
        ):
            raise ValueError("Incomplete or inconsistent billing capture")
        return self

    @classmethod
    def decode(cls, raw: bytes, plan: Plan) -> Manifest:
        m = cls.model_validate_json(raw)
        if m.encode() != raw or any(getattr(m, k) != getattr(plan, k) for k in Plan.model_fields):
            raise ValueError("Unexpected source, key version or image")
        return m


class _CaptureID(BaseModel):
    capture_id: UUID


def find_capture(store: Store, generation: str, digest: str) -> tuple[str, bytes] | None:
    """Find one exact publication after a lost reply, across the shared repository."""
    found = None
    for sid in store.snapshots():
        raw = store.read(sid, "manifest.json", 1024 * 1024)
        if str(_CaptureID.model_validate_json(raw).capture_id) != generation:
            continue
        if found or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("Ambiguous publication")
        found = sid, raw
    return found
