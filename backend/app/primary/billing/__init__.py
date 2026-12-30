"""One stopped-writer cut for the pinned, isolated Invoice Ninja pilot."""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from ..artifacts import staging, validate_backup_artifact, write_backup_bytes
from ..manifest import MAX_BYTES, PATHS, Manifest, Plan
from . import files

restore_capability = "manual"  # Only detached extraction is shipped.
IMAGES = (
    "da464a12c1f486afe70ed2fdb68e6aebc0a13073c11c882a0ec64d1cb5f3e70e",
    "5f6879400661ce93f2d9080c9855cb8b3e2a65b1a509986abb21e78f44268b00",
    "144b24fd704def7924df78fac0fc838b95c576bdf332d36884b285eca2a010ad",
)


def key_version(key: bytes) -> str:
    if not key:
        raise ValueError("Application key unavailable")
    return "app-" + hashlib.sha256(key).hexdigest()


def lab_plan(key: bytes) -> Plan:
    return Plan(source_id=UUID(int=12), software=IMAGES, key_versions=(key_version(key),))


def probe(plan: Plan, key: bytes, images: tuple[str, ...], storage: str) -> None:
    if plan != lab_plan(key) or images != IMAGES or storage != "local":
        raise ValueError("Unsupported billing source, runtime or key")


def validate_dump(data: bytes) -> set[bytes]:
    if (
        len(data) > 64 * 1024 * 1024
        or not data.startswith(b"-- MySQL dump ")
        or not re.search(rb"\n-- Dump completed on [0-9: -]+\n\Z", data)
        or re.search(rb"^(?:USE |DROP |CREATE DATABASE |SET @@GLOBAL\.)", data, re.MULTILINE)
    ):
        raise ValueError("Incomplete or unsupported database dump")
    names = re.findall(rb"^CREATE TABLE `([A-Za-z0-9_]+)` ", data, re.MULTILINE)
    if not {b"invoices", b"documents", b"clients"}.issubset(names) or len(set(names)) != len(names):
        raise ValueError("Missing or repeated tables")
    return set(names)


@contextmanager
def capture(
    plan: Plan,
    scratch: Path,
    marker: UUID,
    capture_id: UUID,
    key: bytes,
    images: tuple[str, ...],
    storage: str,
    drain: Callable[[], AbstractContextManager[None]],
    dump: Callable[[], bytes],
    roots: Callable[[], tuple[Path, Path]],
    healthy: Callable[[], bool],
    *,
    recovery_manual: Callable[[datetime], bytes] | None = None,
) -> Iterator[tuple[Path, Manifest]]:
    probe(plan, key, images, storage)
    with staging(
        scratch,
        scratch_id=marker,
        capture_id=capture_id,
        source_id=plan.source_id,
        quota_bytes=MAX_BYTES + 1024 * 1024,  # bounded manifest and sidecars
        deadline=time.monotonic() + 600,
    ) as stage:
        started = datetime.now(timezone.utc)
        if healthy() is not True:
            raise ValueError("Unconfirmed billing source")
        with drain():
            cut = datetime.now(timezone.utc)
            sql = dump()
            validate_dump(sql)
            members = (sql, *files.pack(*roots()))
        if healthy() is not True:
            raise ValueError("Unconfirmed billing resume")
        if sum(map(len, members)) > MAX_BYTES:
            raise ValueError("Combined billing bundle exceeds quota")
        results = tuple(
            write_backup_bytes(stage, path, data, cut_time=cut, consistency_method="writer_barrier")
            for path, data in zip(PATHS, members, strict=True)
        )
        ended = datetime.now(timezone.utc)
        for result in results:
            result.require_interval(started, ended)
            validate_backup_artifact(stage.root, result.sidecar)
        manifest = Manifest(
            **plan.model_dump(),
            capture_id=capture_id,
            started_at=started,
            cut_time=cut,
            ended_at=ended,
            members=tuple(r.sidecar for r in results),
        )
        stage.write_manifest(manifest.encode())
        if recovery_manual is not None:
            stage.write_recovery_manual(recovery_manual(cut))
        stage.check()
        yield stage.root, manifest
        stage.check()


@dataclass(frozen=True)
class Proof:
    capture: UUID
    destination: UUID
    readback: bool
    restart: bool


def prove_pair(expected: tuple[UUID, UUID], proofs: tuple[Proof, ...]) -> None:
    if (
        len(set(expected)) != 2
        or tuple(p.capture for p in proofs) != expected
        or len({p.destination for p in proofs}) != 2
        or any(p.readback is not True or p.restart is not True for p in proofs)
    ):
        raise ValueError("Two distinct complete billing restores required")
