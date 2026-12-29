"""Verify and expire a single published copy under the caller's exclusive target lock."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from contextlib import ExitStack, contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterator

from sqlalchemy.orm import Session

from app.models import Target, TargetRun


@contextmanager
def _directory(
    root: Path, copy: TargetRun, target: Target, *, root_fd: int | None = None
) -> Iterator[tuple[int, str]]:
    path = Path(copy.artifact_path or "")
    parts = path.relative_to(root).parts
    if (
        not root.is_absolute()
        or path.anchor != "/"
        or str(path) != copy.artifact_path
        or ".." in path.parts
        or len(parts) != 3
        or parts[0] != target.slug
        or date.fromisoformat(parts[1]).isoformat() != parts[1]
        or path.name.startswith(".")
        or copy.target_id != target.id
        or not target.plugin_name
        or copy.operation != "backup"
        or copy.status != "success"
        or not copy.artifact_bytes
        or copy.artifact_bytes <= 0
        or not re.fullmatch(r"[0-9a-f]{64}", copy.sha256 or "")
    ):
        raise ValueError("Invalid copy location or ownership")

    # Walk from the pinned root or / so even an intermediate symlink cannot redirect the operation.
    with ExitStack() as stack:
        parent = root_fd
        for component in (path.parent.parts if root_fd is None else parts[:-1]):
            parent = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
        assert parent is not None
        yield parent, path.name


def _digest(*fields: object) -> str:
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def _stamp(info: os.stat_result) -> str:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
        raise ValueError("Expected a non-empty regular file with exactly one link")
    return _digest(info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _named(parent: int, name: str) -> str | None:
    try:
        return _stamp(os.stat(name, dir_fd=parent, follow_symlinks=False))
    except FileNotFoundError:
        return None


def _unique_keys(entries: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(entries)
    if len(result) != len(entries):
        raise ValueError("Ambiguous sidecar fields")
    return result


def _sidecar(parent: int, metadata: str) -> tuple[str, bytes]:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(metadata, flags, dir_fd=parent), "rb") as sidecar:
        stamp = _stamp(os.fstat(sidecar.fileno()))
        # A misplaced artifact must not exhaust memory during JSON decoding.
        limit = 4 * 1024 * 1024
        raw = sidecar.read(limit + 1)
        if len(raw) > limit or _named(parent, metadata) != stamp:
            raise ValueError("Sidecar too large or changed during inspection")
        return _digest(stamp, hashlib.sha256(raw).hexdigest()), raw


def _inspect(parent: int, name: str, copy: TargetRun, target: Target) -> tuple[str, str]:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=parent), "rb") as data:
        info = os.fstat(data.fileno())
        artifact = _stamp(info)
        if (
            info.st_size != copy.artifact_bytes
            or hashlib.file_digest(data, "sha256").hexdigest() != copy.sha256
        ):
            raise ValueError("Copy size or digest mismatch")

    metadata = name + ".meta.json"
    evidence, raw = _sidecar(parent, metadata)
    try:
        body = json.loads(raw, object_pairs_hook=_unique_keys)
    except RecursionError as exc:
        raise ValueError("Invalid sidecar nesting") from exc
    if (
        not isinstance(body, dict)
        or body.get("plugin_name") != target.plugin_name
        or body.get("target_slug") != target.slug
        or body.get("artifact_path") != copy.artifact_path
        or type(body.get("artifact_bytes")) is not int
        or body.get("artifact_bytes") != copy.artifact_bytes
        or body.get("sha256") != copy.sha256
    ):
        raise ValueError("Sidecar does not match the recorded copy")
    if _named(parent, name) != artifact:
        raise ValueError("Copy changed during inspection")
    return artifact, evidence


def _fingerprint(parent: int, copy: TargetRun, target: Target, artifact: str, evidence: str) -> str:
    directory = os.fstat(parent)
    return _digest(
        directory.st_dev,
        directory.st_ino,
        copy.id,
        copy.run_id,
        target.id,
        target.slug,
        target.plugin_name,
        copy.artifact_path,
        copy.artifact_bytes,
        copy.sha256,
        artifact,
        evidence,
    )


def inspect_copy(root: Path, copy: TargetRun, target: Target, *, root_fd: int | None = None) -> str:
    """Verify all bytes and bind the decision to this record and both filesystem identities."""
    with _directory(root, copy, target, root_fd=root_fd) as (parent, name):
        return _fingerprint(parent, copy, target, *_inspect(parent, name, copy, target))


def recheck_copy(root: Path, copy: TargetRun, target: Target, expected: str) -> None:
    """Reuse a full read only while the exclusive lock and exact identity still hold."""
    with _directory(root, copy, target) as (parent, name):
        artifact = _named(parent, name)
        evidence, _ = _sidecar(parent, name + ".meta.json")
        if not artifact or _fingerprint(parent, copy, target, artifact, evidence) != expected:
            raise ValueError("Verified copy changed during cleanup")


def _refresh(db: Session, copy: TargetRun, target: Target) -> None:
    if db.is_modified(copy) or db.is_modified(target):
        raise ValueError("Uncommitted changes to copy or target")
    db.refresh(copy)
    db.refresh(target)


def expire(db: Session, root: Path, copy: TargetRun, target: Target, fingerprint: str) -> None:
    """Only this call can remove data, after durably recording the verified identities."""
    _refresh(db, copy, target)
    if copy.held or copy.expired_at is not None or copy.deletion_intent is not None:
        raise ValueError("Copy is held, expired or awaiting reconciliation")
    with _directory(root, copy, target) as (parent, name):
        artifact, evidence = _inspect(parent, name, copy, target)
        if _fingerprint(parent, copy, target, artifact, evidence) != fingerprint:
            raise ValueError("Copy changed since inspection")
    intent = f"{fingerprint}:{artifact}:{evidence}"
    copy.deletion_intent = intent
    db.commit()

    # A slow commit can separate the full read from unlink. Reopen the path and
    # compare both named identities immediately before the destructive step.
    _refresh(db, copy, target)
    if copy.deletion_intent != intent or copy.held or copy.expired_at is not None:
        raise ValueError("Copy state changed during expiry")
    with _directory(root, copy, target) as (parent, name):
        if (
            _fingerprint(parent, copy, target, artifact, evidence) != fingerprint
            or _sidecar(parent, name + ".meta.json")[0] != evidence
            or _named(parent, name) != artifact
        ):
            raise ValueError("Copy changed before removal")
        os.unlink(name, dir_fd=parent)
        _finish(db, copy, parent, name, evidence)


def _finish(db: Session, copy: TargetRun, parent: int, name: str, evidence: str) -> None:
    """Make data removal durable before removing its recovery metadata."""
    os.fsync(parent)
    if _named(parent, name) is not None:
        raise ValueError("Could not confirm data removal")
    metadata = name + ".meta.json"
    if _named(parent, metadata) is not None:
        if _sidecar(parent, metadata)[0] != evidence or _named(parent, name) is not None:
            raise ValueError("Sidecar changed after data removal")
        os.unlink(metadata, dir_fd=parent)
        os.fsync(parent)
    if _named(parent, name) is not None or _named(parent, metadata) is not None:
        raise ValueError("Could not confirm copy removal")
    copy.expired_at = datetime.now(timezone.utc)
    copy.deletion_intent = None
    db.commit()


def reconcile(db: Session, root: Path, copy: TargetRun, target: Target) -> None:
    """Complete metadata cleanup or abandon an untouched intent. Never unlink data."""
    _refresh(db, copy, target)
    intent = copy.deletion_intent
    if intent is None:
        return
    if (
        copy.held
        or copy.expired_at is not None
        or not re.fullmatch(r"[0-9a-f]{64}(:[0-9a-f]{64}){2}", intent)
    ):
        raise ValueError("Cannot reconcile this intent")
    fingerprint, artifact, evidence = intent.split(":")
    with _directory(root, copy, target) as (parent, name):
        if _fingerprint(parent, copy, target, artifact, evidence) != fingerprint:
            raise ValueError("Copy record or directory changed after intent")
        if _named(parent, name) is None:
            _finish(db, copy, parent, name, evidence)
            return
        if _inspect(parent, name, copy, target) != (artifact, evidence):
            raise ValueError("Surviving copy changed after intent")
        copy.deletion_intent = None
        db.commit()
