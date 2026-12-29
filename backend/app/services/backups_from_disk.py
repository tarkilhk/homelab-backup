"""Service for scanning and discovering backup artifacts on disk."""

from __future__ import annotations

import errno
import json
import os
import re
import stat
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, List, Optional

from sqlalchemy.orm import Session

from app.core.plugins.loader import list_plugins
from app.services import storage

_OPEN_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_MAX_SIDECAR_BYTES = 4 * 1024 * 1024
_READ_CHUNK_BYTES = 64 * 1024
DEFAULT_SCAN_TIMEOUT_SECONDS = 30.0
_BACKEND_DIR = Path(__file__).resolve().parents[2]
SCAN_SUBPROCESS_COMMAND: tuple[str, ...] = (
    sys.executable,
    "-m",
    "app.services.backups_from_disk",
)


def _read_bounded_fd(fd: int, limit: int) -> bytes:
    """Read up to limit + 1 bytes from an open file descriptor, propagating I/O errors."""
    chunks: list[bytes] = []
    remaining = limit + 1
    while remaining > 0:
        chunk = os.read(fd, min(_READ_CHUNK_BYTES, remaining))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _inspect_artifact(file_path: Path) -> Optional[tuple[int, str]]:
    """Open an artifact without following symlinks and verify it is a readable regular file."""
    try:
        fd = os.open(file_path, _OPEN_FLAGS)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None
        raise

    try:
        stat_result = os.fstat(fd)
        if not stat.S_ISREG(stat_result.st_mode) or stat_result.st_size <= 0:
            return None
        if not os.read(fd, 1):
            return None
        return stat_result.st_size, datetime.fromtimestamp(stat_result.st_mtime).isoformat()
    finally:
        os.close(fd)


def _read_sidecar_metadata(sidecar_path: Path) -> Optional[dict[str, Any]]:
    """Open and read a bounded regular sidecar JSON file, propagating I/O errors."""
    try:
        fd = os.open(sidecar_path, _OPEN_FLAGS)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None
        raise

    try:
        sidecar_stat = os.fstat(fd)
        if (
            not stat.S_ISREG(sidecar_stat.st_mode)
            or not 0 < sidecar_stat.st_size <= _MAX_SIDECAR_BYTES
        ):
            return None
        raw = _read_bounded_fd(fd, _MAX_SIDECAR_BYTES)
    finally:
        os.close(fd)

    if not raw or len(raw) > _MAX_SIDECAR_BYTES:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    return data


class BackupFromDisk:
    """Represents a backup artifact found on disk."""

    def __init__(
        self,
        *,
        artifact_path: str,
        target_slug: Optional[str] = None,
        date: Optional[str] = None,
        plugin_name: Optional[str] = None,
        file_size: int,
        modified_at: str,
        metadata_source: str = "inferred",  # "sidecar" or "inferred"
    ):
        self.artifact_path = artifact_path
        self.target_slug = target_slug
        self.date = date
        self.plugin_name = plugin_name
        self.file_size = file_size
        self.modified_at = modified_at
        self.metadata_source = metadata_source

    def to_dict(self) -> dict[str, Any]:
        return {
            "artifact_path": self.artifact_path,
            "target_slug": self.target_slug,
            "date": self.date,
            "plugin_name": self.plugin_name,
            "file_size": self.file_size,
            "modified_at": self.modified_at,
            "metadata_source": self.metadata_source,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BackupFromDisk:
        if not isinstance(data, Mapping):
            raise ValueError("Backup entry must be an object")
        artifact_path = data["artifact_path"]
        target_slug = data.get("target_slug")
        date = data.get("date")
        plugin_name = data.get("plugin_name")
        file_size = data["file_size"]
        modified_at = data["modified_at"]
        metadata_source = data["metadata_source"]
        if (
            not isinstance(artifact_path, str)
            or (target_slug is not None and not isinstance(target_slug, str))
            or (date is not None and not isinstance(date, str))
            or (plugin_name is not None and not isinstance(plugin_name, str))
            or type(file_size) is not int
            or file_size < 0
            or not isinstance(modified_at, str)
            or not isinstance(metadata_source, str)
        ):
            raise ValueError("Backup entry has invalid field types")
        return cls(
            artifact_path=artifact_path,
            target_slug=target_slug,
            date=date,
            plugin_name=plugin_name,
            file_size=file_size,
            modified_at=modified_at,
            metadata_source=metadata_source,
        )


def scan_backups_on_disk(
    *,
    backup_base_path: Optional[str] = None,
) -> List[BackupFromDisk]:
    """Scan the verified backup repository and return finalized backup artifacts on disk.

    Raises OSError / RepositoryError / PermissionError if the repository identity
    cannot be verified or if any directory or file cannot be read during the scan.
    Never silently returns partial results on midway permission or I/O failures.
    """
    base, fd, _ = storage._open_verified_root(
        Path(backup_base_path) if backup_base_path is not None else None
    )
    try:
        artifacts = _walk_inventory(Path(f"/proc/self/fd/{fd}"), base)
        storage.check_root_unchanged(base, fd)
        return artifacts
    finally:
        os.close(fd)


def _walk_inventory(root: Path, base: Path) -> List[BackupFromDisk]:
    known_plugins = {plugin["key"] for plugin in list_plugins()}

    artifacts: List[BackupFromDisk] = []

    # Walk the directory structure: <root>/<target_slug>/<YYYY-MM-DD>/...
    for target_slug_dir in root.iterdir():
        if target_slug_dir.is_symlink() or not target_slug_dir.is_dir():
            continue

        target_slug = target_slug_dir.name

        # Skip hidden directories and special directories
        if target_slug.startswith("."):
            continue

        for date_dir in target_slug_dir.iterdir():
            if date_dir.is_symlink() or not date_dir.is_dir():
                continue

            date_str = date_dir.name
            # Validate date format YYYY-MM-DD
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_str):
                continue

            # Scan for artifact files in this date directory
            for file_path in date_dir.iterdir():
                # Skip sidecar files and hidden files
                if file_path.name.endswith(".meta.json") or file_path.name.startswith("."):
                    continue

                artifact_info = _inspect_artifact(file_path)
                if artifact_info is None:
                    continue
                file_size, modified_at = artifact_info
                artifact_path = str(base / file_path.relative_to(root))

                # A sidecar is untrusted input. Never echo arbitrary metadata.
                sidecar_data = _read_sidecar_metadata(Path(f"{file_path}.meta.json"))
                if (
                    sidecar_data
                    and sidecar_data.get("artifact_path") == artifact_path
                    and sidecar_data.get("target_slug") == target_slug
                    and isinstance(sidecar_data.get("plugin_name"), str)
                    and sidecar_data["plugin_name"] in known_plugins
                ):
                    artifacts.append(
                        BackupFromDisk(
                            artifact_path=artifact_path,
                            target_slug=target_slug,
                            date=date_str,
                            plugin_name=sidecar_data["plugin_name"],
                            file_size=file_size,
                            modified_at=modified_at,
                            metadata_source="sidecar",
                        )
                    )

    return artifacts


def _scan_timeout_seconds(override: Optional[float] = None) -> float:
    if override is not None:
        return override
    raw = os.environ.get("HB_DISK_SCAN_TIMEOUT_SECONDS", "").strip()
    if not raw:
        return DEFAULT_SCAN_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_SCAN_TIMEOUT_SECONDS
    return value if value > 0 else DEFAULT_SCAN_TIMEOUT_SECONDS


def _scan_subprocess_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for key in ("PATH", "TZ", "LANG", "LC_ALL", "HB_REPOSITORY_ID"):
        value = os.environ.get(key)
        if value is not None:
            env[key] = value
    existing_pythonpath = os.environ.get("PYTHONPATH", "")
    backend_str = str(_BACKEND_DIR)
    env["PYTHONPATH"] = (
        f"{backend_str}{os.pathsep}{existing_pythonpath}" if existing_pythonpath else backend_str
    )
    return env


def scan_backups_in_subprocess(
    *,
    backup_base_path: Optional[str] = None,
    timeout_seconds: Optional[float] = None,
    scan_command: Optional[Sequence[str]] = None,
) -> List[BackupFromDisk]:
    """Run the disk scan in a bounded, killable subprocess with no HTTP path override."""
    root = storage.REPOSITORY_ROOT if backup_base_path is None else Path(backup_base_path)
    effective_timeout = _scan_timeout_seconds(timeout_seconds)
    cmd = list(scan_command) if scan_command is not None else list(SCAN_SUBPROCESS_COMMAND)
    payload = json.dumps({"root": str(root)}).encode("utf-8")

    try:
        completed = subprocess.run(
            cmd,
            input=payload,
            capture_output=True,
            cwd=str(_BACKEND_DIR),
            env=_scan_subprocess_env(),
            timeout=effective_timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(
            f"Backup disk scan timed out after {effective_timeout:g} seconds"
        ) from exc

    if completed.returncode != 0:
        raise OSError("Backup disk scan subprocess failed")

    try:
        raw_items = json.loads(completed.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, TypeError) as exc:
        raise OSError("Backup disk scan returned invalid output") from exc

    if not isinstance(raw_items, list):
        raise OSError("Backup disk scan returned invalid output")

    try:
        return [BackupFromDisk.from_dict(item) for item in raw_items]
    except (KeyError, ValueError, TypeError) as exc:
        raise OSError("Backup disk scan returned invalid backup entry") from exc


class BackupsFromDiskService:
    """Service for scanning backup directory and discovering artifacts on disk."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def scan_backups(
        self,
        *,
        backup_base_path: Optional[str] = None,
    ) -> List[BackupFromDisk]:
        """Scan the verified backup repository and return finalized backup artifacts on disk."""
        return scan_backups_on_disk(backup_base_path=backup_base_path)


def _subprocess_main() -> int:
    try:
        raw = sys.stdin.buffer.read()
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("root"), str):
            return 1
        backups = scan_backups_on_disk(backup_base_path=payload["root"])
    except (OSError, ValueError, UnicodeDecodeError):
        return 1
    sys.stdout.write(json.dumps([item.to_dict() for item in backups]))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(_subprocess_main())
