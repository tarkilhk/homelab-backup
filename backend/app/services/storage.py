"""Verified backup repository access and bounded background storage observation."""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import re
import stat
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy.orm import Session

import app.core.db as db_mod
from app.core.subprocesses import run_process_with_timeout
from app.domain.enums import TargetRunOperation, TargetRunStatus
from app.models import Target, TargetRun
from app.services import expiry

logger = logging.getLogger(__name__)

REPOSITORY_ROOT = Path("/backups")
REPOSITORY_ID_FILENAME = ".hb-repository-id"
STATE_DIR: Path | None = None
OBSERVER_STATE_FILENAME = "storage_observation.json"

DEFAULT_OBSERVER_INTERVAL_SECONDS = 60.0
DEFAULT_OBSERVER_TIMEOUT_SECONDS = 30.0
DEFAULT_OBSERVATION_MAX_AGE_SECONDS = 300.0
DEFAULT_MIN_FREE_BYTES = 1024 * 1024
_MAX_MARKER_BYTES = 4096
_MAX_STATE_FILE_BYTES = 16 * 1024 * 1024

VALID_OBSERVATION_STATUSES = frozenset(
    {
        "ok",
        "absent",
        "wrong",
        "read_only",
        "full",
        "unreadable",
        "timeout",
        "error",
    }
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_BACKEND_DIR = Path(__file__).resolve().parents[2]


class RepositoryError(OSError):
    """Typed OSError for backup repository identity, access, or capacity failures."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ProbeCandidate:
    """Non-secret TargetRun fields needed to verify one copy via expiry.inspect_copy."""

    id: int
    run_id: int
    target_id: int
    target_slug: str
    plugin_name: str
    operation: str
    status: str
    artifact_path: str
    artifact_bytes: int
    sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "run_id": self.run_id,
            "target_id": self.target_id,
            "target_slug": self.target_slug,
            "plugin_name": self.plugin_name,
            "operation": self.operation,
            "status": self.status,
            "artifact_path": self.artifact_path,
            "artifact_bytes": self.artifact_bytes,
            "sha256": self.sha256,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProbeCandidate:
        return cls(
            id=int(data["id"]),
            run_id=int(data["run_id"]),
            target_id=int(data["target_id"]),
            target_slug=str(data["target_slug"]),
            plugin_name=str(data["plugin_name"]),
            operation=str(data["operation"]),
            status=str(data["status"]),
            artifact_path=str(data["artifact_path"]),
            artifact_bytes=int(data["artifact_bytes"]),
            sha256=str(data["sha256"]),
        )


@dataclass(frozen=True)
class RepositoryObservation:
    """Persisted summary of one bounded background storage observation."""

    observed_at: datetime
    heartbeat_at: datetime
    status: str
    repository_identity_ok: bool
    writable: bool
    empty: bool
    free_bytes: int | None
    total_bytes: int | None
    verified_target_run_ids: tuple[int, ...]
    unverified_target_run_ids: tuple[int, ...]
    scan_complete: bool
    duration_seconds: float
    probe_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "observed_at": _aware_utc(self.observed_at).isoformat(),
            "heartbeat_at": _aware_utc(self.heartbeat_at).isoformat(),
            "status": self.status,
            "repository_identity_ok": self.repository_identity_ok,
            "writable": self.writable,
            "empty": self.empty,
            "free_bytes": self.free_bytes,
            "total_bytes": self.total_bytes,
            "verified_target_run_ids": list(self.verified_target_run_ids),
            "unverified_target_run_ids": list(self.unverified_target_run_ids),
            "scan_complete": self.scan_complete,
            "duration_seconds": self.duration_seconds,
            "probe_error": self.probe_error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RepositoryObservation:
        if not isinstance(data, dict):
            raise ValueError("Observation payload must be a JSON object")
        status = data.get("status")
        if not isinstance(status, str) or status not in VALID_OBSERVATION_STATUSES:
            raise ValueError("Invalid observation status")
        observed_at = _parse_utc(data.get("observed_at"))
        heartbeat_at = _parse_utc(data.get("heartbeat_at"))
        repository_identity_ok = _require_bool(data.get("repository_identity_ok"))
        writable = _require_bool(data.get("writable"))
        empty = _require_bool(data.get("empty"))
        scan_complete = _require_bool(data.get("scan_complete"))
        free_bytes = _optional_non_negative_int(data.get("free_bytes"))
        total_bytes = _optional_non_negative_int(data.get("total_bytes"))
        verified_ids = _require_int_tuple(data.get("verified_target_run_ids"))
        unverified_ids = _require_int_tuple(data.get("unverified_target_run_ids"))
        duration = data.get("duration_seconds")
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) or duration < 0:
            raise ValueError("Invalid duration_seconds")
        probe_error = data.get("probe_error")
        if probe_error is not None and not isinstance(probe_error, str):
            raise ValueError("Invalid probe_error")
        return cls(
            observed_at=observed_at,
            heartbeat_at=heartbeat_at,
            status=status,
            repository_identity_ok=repository_identity_ok,
            writable=writable,
            empty=empty,
            free_bytes=free_bytes,
            total_bytes=total_bytes,
            verified_target_run_ids=verified_ids,
            unverified_target_run_ids=unverified_ids,
            scan_complete=scan_complete,
            duration_seconds=float(duration),
            probe_error=probe_error,
        )


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_utc(value: object) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError("Expected ISO-8601 timestamp string")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Timestamp must include timezone")
    return parsed.astimezone(timezone.utc)


def _require_bool(value: object) -> bool:
    if type(value) is not bool:
        raise ValueError("Expected boolean field")
    return value


def _optional_non_negative_int(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise ValueError("Expected non-negative int or null")
    return value


def _require_int_tuple(value: object) -> tuple[int, ...]:
    if not isinstance(value, list) or not all(type(item) is int and item > 0 for item in value):
        raise ValueError("Expected list of positive integers")
    return tuple(value)


def _positive_float_env(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _min_free_bytes() -> int:
    raw = os.environ.get("HB_REPOSITORY_MIN_FREE_BYTES", "").strip()
    if not raw:
        return DEFAULT_MIN_FREE_BYTES
    try:
        value = int(raw)
    except ValueError as exc:
        raise RepositoryError("HB_REPOSITORY_MIN_FREE_BYTES is invalid", code="wrong") from exc
    if value < 0:
        raise RepositoryError("HB_REPOSITORY_MIN_FREE_BYTES must be non-negative", code="wrong")
    return value


def observation_state_path(state_path: Path | None = None) -> Path:
    if state_path is not None:
        return Path(state_path)
    base_dir = STATE_DIR if STATE_DIR is not None else db_mod.DB_DIR
    return Path(base_dir) / OBSERVER_STATE_FILENAME


def _expected_repository_id() -> str:
    expected = os.environ.get("HB_REPOSITORY_ID", "")
    if (
        not expected
        or expected.strip() != expected
        or not expected.isprintable()
        or any(ch in expected for ch in "\r\n")
    ):
        raise RepositoryError("HB_REPOSITORY_ID is not configured", code="wrong")
    return expected


def _open_verified_root(root: Path | None = None) -> tuple[Path, int, str]:
    base = REPOSITORY_ROOT if root is None else Path(root)
    if not base.is_absolute():
        raise RepositoryError("Repository root path must be absolute", code="wrong")

    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        dir_fd = os.open(base, dir_flags)
    except FileNotFoundError as exc:
        raise RepositoryError("Backup repository directory is absent", code="absent") from exc
    except PermissionError as exc:
        raise RepositoryError(
            "Backup repository directory is unreadable", code="unreadable"
        ) from exc
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
            raise RepositoryError(
                "Backup repository path is a symlink or not a directory", code="wrong"
            ) from exc
        raise RepositoryError(
            "Backup repository directory cannot be opened", code="unreadable"
        ) from exc

    try:
        id_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            id_fd = os.open(REPOSITORY_ID_FILENAME, id_flags, dir_fd=dir_fd)
        except FileNotFoundError as exc:
            raise RepositoryError("Repository identity file is absent", code="absent") from exc
        except PermissionError as exc:
            raise RepositoryError(
                "Repository identity file is unreadable", code="unreadable"
            ) from exc
        except OSError as exc:
            if exc.errno in {errno.ELOOP, errno.EISDIR}:
                raise RepositoryError(
                    "Repository identity file must be a plain file", code="wrong"
                ) from exc
            raise RepositoryError(
                "Repository identity file cannot be opened", code="unreadable"
            ) from exc

        try:
            info = os.fstat(id_fd)
            if not stat.S_ISREG(info.st_mode):
                raise RepositoryError("Repository identity file must be a plain file", code="wrong")
            if info.st_size <= 0 or info.st_size > _MAX_MARKER_BYTES:
                raise RepositoryError("Repository identity file is empty or invalid", code="wrong")
            raw_bytes = os.read(id_fd, _MAX_MARKER_BYTES + 1)
        finally:
            os.close(id_fd)

        if not raw_bytes or len(raw_bytes) > _MAX_MARKER_BYTES:
            raise RepositoryError("Repository identity file is empty or invalid", code="wrong")
        try:
            decoded = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RepositoryError(
                "Repository identity file is not valid UTF-8", code="wrong"
            ) from exc

        actual = decoded.rstrip("\r\n")
        if (
            not actual
            or actual.strip() != actual
            or not actual.isprintable()
            or any(ch in actual for ch in "\r\n")
        ):
            raise RepositoryError("Repository identity file is empty or malformed", code="wrong")

        expected = _expected_repository_id()
        if actual != expected:
            raise RepositoryError(
                "Repository identity does not match HB_REPOSITORY_ID", code="wrong"
            )

        return base, dir_fd, actual
    except BaseException:
        os.close(dir_fd)
        raise


def check_root_unchanged(base: Path, dir_fd: int) -> None:
    """Recheck the configured marker and compare the current root with the pinned directory."""
    try:
        _, current_fd, _ = _open_verified_root(base)
        try:
            if not os.path.samestat(os.fstat(dir_fd), os.fstat(current_fd)):
                raise RepositoryError("Backup repository changed during scan", code="wrong")
        finally:
            os.close(current_fd)
    except RepositoryError:
        raise
    except OSError as exc:
        raise RepositoryError("Cannot recheck backup repository", code="unreadable") from exc


def repository_root(root: Path | None = None) -> Path:
    """Return /backups only when HB_REPOSITORY_ID matches plain file .hb-repository-id."""
    base, dir_fd, _ = _open_verified_root(root)
    os.close(dir_fd)
    return base


def _stat_repository_space(dir_fd: int) -> tuple[int, int, bool, bool]:
    """Return (free_bytes, total_bytes, st_rdonly_flag, out_of_space)."""
    vfs = os.statvfs(dir_fd)
    block_size = int(vfs.f_frsize or vfs.f_bsize or 0)
    free_bytes = int(vfs.f_bavail) * block_size
    total_bytes = int(vfs.f_blocks) * block_size
    st_rdonly = getattr(os, "ST_RDONLY", 0)
    is_rdonly = bool(st_rdonly and (vfs.f_flag & st_rdonly))
    min_free = _min_free_bytes()
    out_of_inodes = vfs.f_files > 0 and vfs.f_favail == 0
    is_full = vfs.f_bavail == 0 or free_bytes < min_free or out_of_inodes
    return free_bytes, total_bytes, is_rdonly, is_full


def _check_writable_and_space(dir_fd: int) -> tuple[int, int]:
    free_bytes, total_bytes, is_rdonly, is_full = _stat_repository_space(dir_fd)
    if is_rdonly:
        raise RepositoryError("Backup repository filesystem is read-only", code="read_only")
    if not os.access(".", os.W_OK | os.X_OK, dir_fd=dir_fd):
        raise RepositoryError("Backup repository directory is read-only", code="read_only")
    if is_full:
        raise RepositoryError("Backup repository filesystem is full", code="full")

    o_tmpfile = getattr(os, "O_TMPFILE", 0)
    if o_tmpfile:
        try:
            tmp_fd = os.open(".", os.O_RDWR | o_tmpfile, 0o600, dir_fd=dir_fd)
        except OSError as exc:
            if exc.errno in {errno.EROFS, errno.EACCES, errno.EPERM}:
                raise RepositoryError(
                    "Backup repository filesystem is read-only", code="read_only"
                ) from exc
            if exc.errno in {errno.ENOSPC, errno.EDQUOT}:
                raise RepositoryError("Backup repository filesystem is full", code="full") from exc
            if exc.errno not in {errno.EOPNOTSUPP, errno.EINVAL, errno.EISDIR, errno.ENOTSUP}:
                raise RepositoryError(
                    "Backup repository writability probe failed", code="unreadable"
                ) from exc
        else:
            try:
                os.write(tmp_fd, b"\0")
            except OSError as exc:
                if exc.errno in {errno.ENOSPC, errno.EDQUOT}:
                    raise RepositoryError(
                        "Backup repository filesystem is full", code="full"
                    ) from exc
                if exc.errno in {errno.EROFS, errno.EACCES, errno.EPERM}:
                    raise RepositoryError(
                        "Backup repository filesystem is read-only", code="read_only"
                    ) from exc
                raise RepositoryError(
                    "Backup repository writability probe failed", code="unreadable"
                ) from exc
            finally:
                os.close(tmp_fd)

    return free_bytes, total_bytes


def require_writable_repository(root: Path | None = None) -> Path:
    """Verify repository identity, writability, and free space without creating directories."""
    base, dir_fd, _ = _open_verified_root(root)
    try:
        _check_writable_and_space(dir_fd)
        return base
    finally:
        os.close(dir_fd)


def collect_probe_candidates(db: Session) -> list[ProbeCandidate]:
    """Select active, non-expired backup TargetRuns eligible for filesystem verification."""
    rows = (
        db.query(TargetRun, Target)
        .join(Target, Target.id == TargetRun.target_id)
        .filter(
            Target.archived_at.is_(None),
            TargetRun.operation == TargetRunOperation.BACKUP.value,
            TargetRun.status == TargetRunStatus.SUCCESS.value,
            TargetRun.finished_at.is_not(None),
            TargetRun.artifact_path.is_not(None),
            TargetRun.artifact_bytes.is_not(None),
            TargetRun.artifact_bytes > 0,
            TargetRun.sha256.is_not(None),
            TargetRun.expired_at.is_(None),
            TargetRun.deletion_intent.is_(None),
        )
        .order_by(TargetRun.id.asc())
        .all()
    )
    candidates: list[ProbeCandidate] = []
    for copy, target in rows:
        if (
            not target.plugin_name
            or not copy.artifact_path
            or not copy.sha256
            or _SHA256_RE.fullmatch(copy.sha256) is None
        ):
            continue
        candidates.append(
            ProbeCandidate(
                id=int(copy.id),
                run_id=int(copy.run_id),
                target_id=int(target.id),
                target_slug=str(target.slug),
                plugin_name=str(target.plugin_name),
                operation=str(copy.operation),
                status=str(copy.status),
                artifact_path=str(copy.artifact_path),
                artifact_bytes=int(copy.artifact_bytes),
                sha256=str(copy.sha256),
            )
        )
    return candidates


def probe_repository_sync(
    root: Path,
    candidates: Sequence[ProbeCandidate],
    *,
    now: datetime | None = None,
) -> RepositoryObservation:
    """Synchronously probe repository identity, space, writability, and candidate readability."""
    started = time.monotonic()
    observed = _aware_utc(now or datetime.now(timezone.utc))
    all_candidate_ids = tuple(sorted(c.id for c in candidates))

    dir_fd: int | None = None
    try:
        base, dir_fd, _ = _open_verified_root(root)
        free_bytes: int | None = None
        total_bytes: int | None = None
        writable = False
        storage_status = "ok"
        probe_error: str | None = None
        try:
            free_bytes, total_bytes, _, _ = _stat_repository_space(dir_fd)
            _check_writable_and_space(dir_fd)
            writable = True
        except RepositoryError as exc:
            storage_status = exc.code
            probe_error = exc.code
            writable = False
        except OSError:
            storage_status = "unreadable"
            probe_error = "unreadable"
            writable = False

        try:
            entries = os.listdir(dir_fd)
        except OSError:
            check_root_unchanged(base, dir_fd)
            finished = _aware_utc(now or datetime.now(timezone.utc))
            return RepositoryObservation(
                observed_at=finished,
                heartbeat_at=finished,
                status="unreadable",
                repository_identity_ok=True,
                writable=False,
                empty=False,
                free_bytes=free_bytes,
                total_bytes=total_bytes,
                verified_target_run_ids=(),
                unverified_target_run_ids=all_candidate_ids,
                scan_complete=False,
                duration_seconds=max(time.monotonic() - started, 0.0),
                probe_error="unreadable",
            )

        visible_entries = [name for name in entries if not name.startswith(".")]
        is_empty = len(visible_entries) == 0

        verified_ids: list[int] = []
        unverified_ids: list[int] = []
        scan_complete = True

        for candidate in candidates:
            copy_ns = SimpleNamespace(
                id=candidate.id,
                run_id=candidate.run_id,
                target_id=candidate.target_id,
                operation=candidate.operation,
                status=candidate.status,
                artifact_path=candidate.artifact_path,
                artifact_bytes=candidate.artifact_bytes,
                sha256=candidate.sha256,
            )
            target_ns = SimpleNamespace(
                id=candidate.target_id,
                slug=candidate.target_slug,
                plugin_name=candidate.plugin_name,
            )
            try:
                fingerprint = expiry.inspect_copy(base, copy_ns, target_ns, root_fd=dir_fd)  # type: ignore[arg-type]
            except (ValueError, FileNotFoundError, NotADirectoryError, IsADirectoryError):
                unverified_ids.append(candidate.id)
            except PermissionError:
                unverified_ids.append(candidate.id)
                scan_complete = False
                if storage_status == "ok":
                    storage_status = "unreadable"
                probe_error = probe_error or "unreadable"
            except OSError as exc:
                unverified_ids.append(candidate.id)
                if exc.errno != errno.ELOOP:
                    scan_complete = False
                    if storage_status == "ok":
                        storage_status = "unreadable"
                    probe_error = probe_error or "unreadable"
            else:
                if isinstance(fingerprint, str) and fingerprint:
                    verified_ids.append(candidate.id)
                else:
                    unverified_ids.append(candidate.id)

        check_root_unchanged(base, dir_fd)
    except OSError as exc:
        code = exc.code if isinstance(exc, RepositoryError) else "unreadable"
        finished = _aware_utc(now or datetime.now(timezone.utc))
        return RepositoryObservation(
            observed_at=finished,
            heartbeat_at=finished,
            status=code,
            repository_identity_ok=False,
            writable=False,
            empty=False,
            free_bytes=None,
            total_bytes=None,
            verified_target_run_ids=(),
            unverified_target_run_ids=all_candidate_ids,
            scan_complete=False,
            duration_seconds=max(time.monotonic() - started, 0.0),
            probe_error=code,
        )
    finally:
        if dir_fd is not None:
            os.close(dir_fd)

    finished = _aware_utc(now or datetime.now(timezone.utc))
    if observed > finished:
        finished = observed
    return RepositoryObservation(
        observed_at=finished,
        heartbeat_at=finished,
        status=storage_status,
        repository_identity_ok=True,
        writable=writable,
        empty=is_empty,
        free_bytes=free_bytes,
        total_bytes=total_bytes,
        verified_target_run_ids=tuple(sorted(verified_ids)),
        unverified_target_run_ids=tuple(sorted(unverified_ids)),
        scan_complete=scan_complete,
        duration_seconds=max(time.monotonic() - started, 0.0),
        probe_error=probe_error,
    )


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save_observation(
    observation: RepositoryObservation,
    *,
    state_path: Path | None = None,
) -> Path:
    """Persist one storage observation atomically to local state storage."""
    target = observation_state_path(state_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    payload = json.dumps(observation.to_dict(), sort_keys=True).encode("utf-8")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
        _fsync_dir(target.parent)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def load_observation(*, state_path: Path | None = None) -> RepositoryObservation | None:
    """Load the cached local storage observation without touching the backup repository."""
    target = observation_state_path(state_path)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(target, flags)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_size <= 0
                or info.st_size > _MAX_STATE_FILE_BYTES
            ):
                return None
            raw = handle.read(_MAX_STATE_FILE_BYTES + 1)
    except OSError:
        return None
    if not raw or len(raw) > _MAX_STATE_FILE_BYTES:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
        return RepositoryObservation.from_dict(data)
    except (UnicodeDecodeError, ValueError, TypeError):
        return None


def max_observation_age_seconds(override: float | None = None) -> float:
    if override is not None:
        return override
    return _positive_float_env(
        "HB_OBSERVATION_MAX_AGE_SECONDS", DEFAULT_OBSERVATION_MAX_AGE_SECONDS
    )


def is_observation_fresh(
    observation: RepositoryObservation | None,
    *,
    now: datetime | None = None,
    max_age_seconds: float | None = None,
) -> bool:
    if observation is None:
        return False
    current = _aware_utc(now or datetime.now(timezone.utc))
    observed = _aware_utc(observation.observed_at)
    if observed > current + timedelta(seconds=60):
        return False
    age = (current - observed).total_seconds()
    return age <= max_observation_age_seconds(max_age_seconds)


def effective_observation_status(
    observation: RepositoryObservation | None,
    *,
    now: datetime | None = None,
    max_age_seconds: float | None = None,
) -> tuple[str, bool]:
    """Return (status_label, is_fresh) for the cached observation."""
    if observation is None:
        return "never_observed", False
    if not is_observation_fresh(observation, now=now, max_age_seconds=max_age_seconds):
        return "stale", False
    if not observation.scan_complete and observation.status == "ok":
        return "unreadable", True
    return observation.status, True


def _probe_subprocess_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for key in ("PATH", "TZ", "LANG", "LC_ALL", "HB_REPOSITORY_ID", "HB_REPOSITORY_MIN_FREE_BYTES"):
        value = os.environ.get(key)
        if value is not None:
            env[key] = value
    existing_pythonpath = os.environ.get("PYTHONPATH", "")
    backend_str = str(_BACKEND_DIR)
    env["PYTHONPATH"] = (
        f"{backend_str}{os.pathsep}{existing_pythonpath}" if existing_pythonpath else backend_str
    )
    return env


async def observe_once(
    *,
    db: Session | None = None,
    session_factory: Callable[[], Session] | None = None,
    root: Path | None = None,
    state_path: Path | None = None,
    timeout_seconds: float | None = None,
    probe_command: Sequence[str] | None = None,
    close_session: bool = True,
) -> RepositoryObservation:
    """Run one bounded, killable repository probe in a subprocess and persist the result."""
    started = time.monotonic()
    effective_timeout = (
        timeout_seconds
        if timeout_seconds is not None
        else _positive_float_env("HB_OBSERVER_TIMEOUT_SECONDS", DEFAULT_OBSERVER_TIMEOUT_SECONDS)
    )
    target_root = REPOSITORY_ROOT if root is None else Path(root)

    candidates: list[ProbeCandidate]
    if db is not None:
        candidates = collect_probe_candidates(db)
    else:
        factory = session_factory
        if factory is None:
            if db_mod.SessionLocal is None:
                db_mod.get_engine()
                assert db_mod.SessionLocal is not None
            factory = db_mod.SessionLocal
        session = factory()
        try:
            candidates = collect_probe_candidates(session)
        finally:
            if close_session:
                session.close()

    request_payload = json.dumps(
        {
            "root": str(target_root),
            "candidates": [c.to_dict() for c in candidates],
        }
    ).encode("utf-8")

    cmd = (
        list(probe_command)
        if probe_command is not None
        else [sys.executable, "-m", "app.services.storage"]
    )
    process = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(_BACKEND_DIR),
        env=_probe_subprocess_env(),
        start_new_session=True,
    )

    all_ids = tuple(sorted(c.id for c in candidates))
    try:
        stdout, _stderr = await run_process_with_timeout(
            process,
            process.communicate(request_payload),
            operation="Repository observation probe",
            process_group=True,
            timeout_seconds=effective_timeout,
        )
    except RuntimeError:
        finished = datetime.now(timezone.utc)
        timeout_obs = RepositoryObservation(
            observed_at=finished,
            heartbeat_at=finished,
            status="timeout",
            repository_identity_ok=False,
            writable=False,
            empty=False,
            free_bytes=None,
            total_bytes=None,
            verified_target_run_ids=(),
            unverified_target_run_ids=all_ids,
            scan_complete=False,
            duration_seconds=max(time.monotonic() - started, 0.0),
            probe_error="timeout",
        )
        save_observation(timeout_obs, state_path=state_path)
        return timeout_obs

    observation: RepositoryObservation
    if process.returncode != 0:
        finished = datetime.now(timezone.utc)
        observation = RepositoryObservation(
            observed_at=finished,
            heartbeat_at=finished,
            status="error",
            repository_identity_ok=False,
            writable=False,
            empty=False,
            free_bytes=None,
            total_bytes=None,
            verified_target_run_ids=(),
            unverified_target_run_ids=all_ids,
            scan_complete=False,
            duration_seconds=max(time.monotonic() - started, 0.0),
            probe_error="probe_failed",
        )
    else:
        try:
            parsed = json.loads(stdout.decode("utf-8"))
            observation = RepositoryObservation.from_dict(parsed)
        except (UnicodeDecodeError, ValueError, TypeError):
            finished = datetime.now(timezone.utc)
            observation = RepositoryObservation(
                observed_at=finished,
                heartbeat_at=finished,
                status="error",
                repository_identity_ok=False,
                writable=False,
                empty=False,
                free_bytes=None,
                total_bytes=None,
                verified_target_run_ids=(),
                unverified_target_run_ids=all_ids,
                scan_complete=False,
                duration_seconds=max(time.monotonic() - started, 0.0),
                probe_error="invalid_probe_output",
            )

    save_observation(observation, state_path=state_path)
    return observation


async def run_observer(
    *,
    interval_seconds: float | None = None,
    timeout_seconds: float | None = None,
    session_factory: Callable[[], Session] | None = None,
    root: Path | None = None,
    state_path: Path | None = None,
    max_iterations: int | None = None,
    close_session: bool = True,
) -> None:
    """Continuously run bounded repository observations independent of HTTP scrapes."""
    interval = (
        interval_seconds
        if interval_seconds is not None
        else _positive_float_env("HB_OBSERVER_INTERVAL_SECONDS", DEFAULT_OBSERVER_INTERVAL_SECONDS)
    )
    iterations = 0
    while max_iterations is None or iterations < max_iterations:
        try:
            await observe_once(
                session_factory=session_factory,
                root=root,
                state_path=state_path,
                timeout_seconds=timeout_seconds,
                close_session=close_session,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error("Background repository observation iteration failed")
            now = datetime.now(timezone.utc)
            try:
                save_observation(
                    RepositoryObservation(
                        observed_at=now,
                        heartbeat_at=now,
                        status="error",
                        repository_identity_ok=False,
                        writable=False,
                        empty=False,
                        free_bytes=None,
                        total_bytes=None,
                        verified_target_run_ids=(),
                        unverified_target_run_ids=(),
                        scan_complete=False,
                        duration_seconds=0.0,
                        probe_error="observer_error",
                    ),
                    state_path=state_path,
                )
            except OSError:
                logger.error("Failed to persist observer error heartbeat")
        iterations += 1
        if max_iterations is not None and iterations >= max_iterations:
            break
        await asyncio.sleep(interval)


def _subprocess_main() -> int:
    raw = sys.stdin.buffer.read()
    payload = json.loads(raw.decode("utf-8"))
    root = Path(payload["root"])
    candidates = [ProbeCandidate.from_dict(item) for item in payload.get("candidates", [])]
    obs = probe_repository_sync(root, candidates)
    sys.stdout.write(json.dumps(obs.to_dict()))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(_subprocess_main())
