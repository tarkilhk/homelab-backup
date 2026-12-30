"""One fixed source per forced SSH command. No repository access on the source."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO, Literal
from uuid import UUID

from pydantic import Field

from .barrier import writer_barrier
from .base import ConsistencyMethod
from .manifest import MAX_BYTES, Contract, Digest
from .sidecar import Sidecar

HEADER_LIMIT = 4096
MEMBER = "data/export"


class Source(Contract):
    source_id: UUID
    service: Literal[
        "calcom",
        "speakr",
        "vaultwarden",
        "gitea",
        "monica",
        "standard_notes",
        "paperless",
        "invoiceninja_composite",
    ]
    version: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,80}$")

    @classmethod
    def binding(cls, service: str | None, config: str | None) -> Source | None:
        try:
            source = cls.model_validate_json(config or "")
        except ValueError:
            return None
        return source if source.service == service else None

    @property
    def method(self) -> ConsistencyMethod:
        return (
            "online_dump"
            if self.service in {"calcom", "invoiceninja_composite"}
            else "writer_barrier"
        )


class ExportReceipt(Contract):
    source: Source
    snapshot_id: Digest
    repository: Digest
    cut: str


class Export(Contract):
    recipe: Literal["remote-v1"] = "remote-v1"
    source: Source
    capture_id: UUID
    cut_time: datetime
    consistency: ConsistencyMethod
    size_bytes: int = Field(gt=0, le=MAX_BYTES)
    sha256: Digest

    @classmethod
    def header(cls, source: Source, capture: UUID, cut: datetime, data: bytes) -> bytes:
        header = cls(
            source=source,
            capture_id=capture,
            cut_time=cut,
            consistency=source.method,
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
        )
        return header.encode()

    def sidecar(self) -> Sidecar:
        return Sidecar(
            capture_id=self.capture_id,
            source_id=self.source.source_id,
            member_path=MEMBER,
            size_bytes=self.size_bytes,
            sha256=self.sha256,
        )

    @classmethod
    def decode(cls, raw: bytes, source: Source) -> Export:
        if len(raw) > HEADER_LIMIT:
            raise ValueError("Oversize manifest")
        export = cls.model_validate_json(raw)
        if (
            raw != export.encode()
            or export.source != source
            or export.consistency != source.method
            or export.cut_time.utcoffset() != timedelta(0)
        ):
            raise ValueError("Unexpected source, release or consistency")
        return export

    def verify(self, data: bytes) -> None:
        if len(data) != self.size_bytes or hashlib.sha256(data).hexdigest() != self.sha256:
            raise ValueError("Incomplete or altered export")


def send_export(
    source: Source,
    request: str,
    snapshot: Callable[[], bytes],
    output: BinaryIO,
    *,
    control: Path | None,
) -> None:
    """The only caller input is a fresh capture ID. No data leaves before resume."""
    capture = UUID(request)
    if str(capture) != request or capture.version != 4:
        raise ValueError("Unexpected request")
    if (control is None) != (source.method == "online_dump"):
        raise ValueError("Incorrect source barrier")
    with writer_barrier(control) if control is not None else nullcontext():
        # A conservative lower bound for the transaction of an online dump.
        cut = datetime.now(timezone.utc)
        data = snapshot()
    output.write(Export.header(source, capture, cut, data) + b"\n")
    output.write(data)
    output.flush()
