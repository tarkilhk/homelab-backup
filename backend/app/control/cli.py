"""Minimal CLI for service-first server mode, worker mode, and trusted local receipt import."""

from __future__ import annotations

import argparse
import fnmatch
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import UUID

try:
    import pysqlite3 as sqlite3  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover - fallback when pysqlite3-binary is absent
    import sqlite3  # type: ignore[no-redef]

from app.primary.base import ConsistencyMethod
from app.primary.exporter import Source as ExportSource
from app.primary.restic import Store

from .catalog import ReceiptMismatchError, ServerCatalog
from .native_api import (
    check_bazarr,
    check_jellyfin,
    check_pihole,
    check_servarr,
    check_termix,
    export_bazarr_to_file,
    export_jellyfin_to_file,
    export_pihole_to_file,
    export_servarr_to_file,
    export_termix_to_file,
    read_secret_value,
)
from .recovery_manual import CaptureKind, DirectorySpec, RecoverySpec, SqliteDatabaseSpec
from .schemas import ReportedProfile, RestoreReceipt
from .server import create_server_app
from .worker import LocalExportProfile, LocalProfile, LocalWorker

_SUBPROCESS_PATH = "/usr/local/bin:/usr/bin:/bin"
logger = logging.getLogger(__name__)
_URL_CRED_RE = re.compile(r"(https?://)[^@\s/]+@")


def _sanitize_stderr(stderr: bytes | None, secret: str = "") -> str:
    """Return a single-line redacted stderr summary safe for operator logs (never leaks secrets)."""
    if not stderr:
        return "(no stderr)"
    text = stderr.decode("utf-8", errors="replace")
    if secret and len(secret) >= 3:
        text = text.replace(secret, "[REDACTED]")
    text = _URL_CRED_RE.sub(r"\1[REDACTED]@", text)
    text = " ".join(text.split())
    return text[:400] if len(text) > 400 else text


def _read_secret_value(secret_file: Path, env_key: str | None = None) -> str:
    """Read a raw secret file or extract `KEY=VALUE` from an env file without logging it."""
    return read_secret_value(secret_file, env_key)


def _parse_directories(raw_dirs: object) -> tuple[DirectorySpec, ...]:
    if not raw_dirs:
        return ()
    if not isinstance(raw_dirs, dict):
        raise ValueError("directories profile block must be an object")
    specs: list[DirectorySpec] = []
    for raw_label, entry in sorted(raw_dirs.items()):
        label = str(raw_label)
        if not label or "/" in label or ".." in label:
            raise ValueError(f"Invalid directory label: {label!r}")
        if isinstance(entry, str):
            specs.append(DirectorySpec(label=label, container_path=str(Path(entry).resolve())))
        elif isinstance(entry, dict):
            cpath = str(Path(str(entry["path"])).resolve())
            hpath = str(entry["host_path"]) if entry.get("host_path") else None
            raw_excl = entry.get("excludes") or []
            if not isinstance(raw_excl, list):
                raise ValueError("directory excludes must be a list")
            specs.append(
                DirectorySpec(
                    label=label,
                    container_path=cpath,
                    host_path=hpath,
                    excludes=tuple(str(x) for x in raw_excl),
                )
            )
        else:
            raise ValueError(f"Invalid directory entry for {label!r}")
    return tuple(specs)


def _is_excluded(rel_posix: str, excludes: tuple[str, ...]) -> bool:
    for pattern in excludes:
        if fnmatch.fnmatch(rel_posix, pattern) or fnmatch.fnmatch(Path(rel_posix).name, pattern):
            return True
    return False


def _add_directories_to_tar(
    tar: tarfile.TarFile,
    directories: tuple[DirectorySpec, ...],
    *,
    skip_paths: frozenset[Path] = frozenset(),
) -> None:
    for d in directories:
        root_dir = Path(d.container_path)
        if not root_dir.is_dir():
            raise RuntimeError(f"Required source directory missing: {d.label}")
        for current_root, dirnames, filenames in os.walk(root_dir, followlinks=False):
            current_path = Path(current_root)
            rel_dir = current_path.relative_to(root_dir)
            kept_dirs: list[str] = []
            for dn in sorted(dirnames):
                rel_child = (rel_dir / dn).as_posix().lstrip("./")
                if not _is_excluded(rel_child, d.excludes) and not _is_excluded(
                    rel_child + "/", d.excludes
                ):
                    kept_dirs.append(dn)
            dirnames[:] = kept_dirs
            for fname in sorted(filenames):
                file_path = current_path / fname
                if file_path.is_symlink() or not file_path.is_file():
                    continue
                if skip_paths and file_path.resolve() in skip_paths:
                    continue
                rel_file = (rel_dir / fname).as_posix().lstrip("./")
                if _is_excluded(rel_file, d.excludes):
                    continue
                arcname = (Path("files") / d.label / rel_dir / fname).as_posix()
                tar.add(file_path, arcname=arcname, recursive=False)


def _check_directories(directories: tuple[DirectorySpec, ...]) -> bool:
    return all(Path(d.container_path).is_dir() for d in directories)


# ---------------------------------------------------------------------------
# 1. MySQL / MariaDB (+ optional directories)
# ---------------------------------------------------------------------------
def _mysql_env(password_file: Path, password_key: str | None) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", _SUBPROCESS_PATH),
        "MYSQL_PWD": _read_secret_value(password_file, password_key),
    }


def _check_mysql_and_dirs(
    mysql_cfg: dict[str, Any], directories: tuple[DirectorySpec, ...]
) -> bool:
    if not _check_directories(directories):
        return False
    password_file = Path(str(mysql_cfg["password_file"])).resolve()
    password_key = str(mysql_cfg["password_key"]) if mysql_cfg.get("password_key") else None
    cmd = [
        "mysql",
        "--protocol=tcp",
        "-h",
        str(mysql_cfg["host"]),
        "-P",
        str(int(mysql_cfg.get("port", 3306))),
        "-u",
        str(mysql_cfg["user"]),
        "-D",
        str(mysql_cfg["database"]),
        "--batch",
        "--skip-column-names",
        "-e",
        "SELECT 1",
    ]
    res = subprocess.run(
        cmd,
        env=_mysql_env(password_file, password_key),
        capture_output=True,
        timeout=15,
        check=False,
    )
    return res.returncode == 0 and res.stdout.strip() == b"1"


def _export_mysql_and_dirs_to_file(
    mysql_cfg: dict[str, Any], directories: tuple[DirectorySpec, ...], dest_file: Path
) -> None:
    password_file = Path(str(mysql_cfg["password_file"])).resolve()
    password_key = str(mysql_cfg["password_key"]) if mysql_cfg.get("password_key") else None
    cmd = [
        "mysqldump",
        "--protocol=tcp",
        "--column-statistics=0",
        "--single-transaction",
        "--routines",
        "--triggers",
        "--hex-blob",
        "--quick",
        "-h",
        str(mysql_cfg["host"]),
        "-P",
        str(int(mysql_cfg.get("port", 3306))),
        "-u",
        str(mysql_cfg["user"]),
        str(mysql_cfg["database"]),
    ]
    secret_val = _read_secret_value(password_file, password_key)
    env = {"PATH": os.environ.get("PATH", _SUBPROCESS_PATH), "MYSQL_PWD": secret_val}
    with tempfile.TemporaryDirectory(dir=dest_file.parent, prefix=".mysql-") as work:
        sql_path = Path(work) / "database.sql"
        with sql_path.open("wb") as out_f:
            res = subprocess.run(
                cmd,
                env=env,
                stdout=out_f,
                stderr=subprocess.PIPE,
                timeout=900,
                check=False,
            )
        if res.returncode != 0 or sql_path.stat().st_size == 0:
            detail = _sanitize_stderr(res.stderr, secret_val)
            logger.warning("mysqldump failed (exit %s): %s", res.returncode, detail)
            raise RuntimeError(f"MySQL dump failed (exit {res.returncode})")
        with tarfile.open(dest_file, mode="w:gz") as tar:
            tar.add(sql_path, arcname="database.sql", recursive=False)
            _add_directories_to_tar(tar, directories)


# ---------------------------------------------------------------------------
# 2. PostgreSQL (+ optional directories)
# ---------------------------------------------------------------------------
def _postgres_env(password_file: Path, password_key: str | None) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", _SUBPROCESS_PATH),
        "PGPASSWORD": _read_secret_value(password_file, password_key),
    }


def _check_postgres_and_dirs(
    pg_cfg: dict[str, Any], directories: tuple[DirectorySpec, ...]
) -> bool:
    if not _check_directories(directories):
        return False
    password_file = Path(str(pg_cfg["password_file"])).resolve()
    password_key = str(pg_cfg["password_key"]) if pg_cfg.get("password_key") else None
    cmd = [
        "psql",
        "-h",
        str(pg_cfg["host"]),
        "-p",
        str(int(pg_cfg.get("port", 5432))),
        "-U",
        str(pg_cfg["user"]),
        "-d",
        str(pg_cfg["database"]),
        "-tAc",
        "SELECT 1",
    ]
    res = subprocess.run(
        cmd,
        env=_postgres_env(password_file, password_key),
        capture_output=True,
        timeout=15,
        check=False,
    )
    return res.returncode == 0 and res.stdout.strip() == b"1"


def _export_postgres_and_dirs_to_file(
    pg_cfg: dict[str, Any], directories: tuple[DirectorySpec, ...], dest_file: Path
) -> None:
    password_file = Path(str(pg_cfg["password_file"])).resolve()
    password_key = str(pg_cfg["password_key"]) if pg_cfg.get("password_key") else None
    fmt = str(pg_cfg.get("format", "sql")).lower()
    if fmt not in {"sql", "custom"}:
        raise ValueError(f"Unsupported postgres format: {fmt!r}")
    arc_name = "database.dump" if fmt == "custom" else "database.sql"
    cmd = [
        "pg_dump",
        "--no-owner",
        "--no-privileges",
        "-h",
        str(pg_cfg["host"]),
        "-p",
        str(int(pg_cfg.get("port", 5432))),
        "-U",
        str(pg_cfg["user"]),
        "-d",
        str(pg_cfg["database"]),
    ]
    if fmt == "custom":
        cmd.append("--format=custom")
    secret_val = _read_secret_value(password_file, password_key)
    env = {"PATH": os.environ.get("PATH", _SUBPROCESS_PATH), "PGPASSWORD": secret_val}
    with tempfile.TemporaryDirectory(dir=dest_file.parent, prefix=".pg-") as work:
        dump_path = Path(work) / arc_name
        with dump_path.open("wb") as out_f:
            res = subprocess.run(
                cmd,
                env=env,
                stdout=out_f,
                stderr=subprocess.PIPE,
                timeout=900,
                check=False,
            )
        if res.returncode != 0 or dump_path.stat().st_size == 0:
            detail = _sanitize_stderr(res.stderr, secret_val)
            logger.warning("pg_dump failed (exit %s): %s", res.returncode, detail)
            raise RuntimeError(f"PostgreSQL dump failed (exit {res.returncode})")
        with tarfile.open(dest_file, mode="w:gz") as tar:
            tar.add(dump_path, arcname=arc_name, recursive=False)
            _add_directories_to_tar(tar, directories)


# ---------------------------------------------------------------------------
# 3. SQLite online backup (+ optional directories)
# ---------------------------------------------------------------------------
def _sqlite_stat_triplet(db_path: Path) -> tuple[tuple[int, int] | None, ...]:
    stats: list[tuple[int, int] | None] = []
    for candidate in (
        db_path,
        Path(f"{db_path}-wal"),
        Path(f"{db_path}-shm"),
    ):
        try:
            st = candidate.stat()
            stats.append((st.st_size, st.st_mtime_ns))
        except FileNotFoundError:
            stats.append(None)
    return tuple(stats)


def _copy_readonly_wal_sqlite(db_path: Path, work_dir: Path) -> Path:
    """Copy a SQLite DB + optional WAL/SHM into a writable temp dir with stability check."""
    staged = work_dir / "ro_copy.sqlite"
    for _ in range(3):
        before = _sqlite_stat_triplet(db_path)
        shutil.copyfile(db_path, staged)
        for suffix in ("-wal", "-shm"):
            side = Path(f"{db_path}{suffix}")
            dest_side = Path(f"{staged}{suffix}")
            if side.is_file():
                shutil.copyfile(side, dest_side)
            elif dest_side.exists():
                dest_side.unlink()
        after = _sqlite_stat_triplet(db_path)
        if before == after:
            return staged
        time.sleep(0.2)
    raise RuntimeError("SQLite files changed continuously during read-only WAL copy")


def _parse_sqlite_databases(sqlite_cfg: dict[str, Any]) -> tuple[SqliteDatabaseSpec, ...]:
    """Parse either multi-DB `databases` map or single-DB `path` into normalized specs."""
    raw_dbs = sqlite_cfg.get("databases")
    if raw_dbs is not None:
        if not isinstance(raw_dbs, dict) or not raw_dbs:
            raise ValueError("sqlite.databases must be a non-empty object")
        specs: list[SqliteDatabaseSpec] = []
        for raw_label, entry in sorted(raw_dbs.items()):
            label = str(raw_label)
            if not label or "/" in label or ".." in label:
                raise ValueError(f"Invalid sqlite database label: {label!r}")
            if isinstance(entry, str):
                specs.append(
                    SqliteDatabaseSpec(label=label, container_path=str(Path(entry).resolve()))
                )
            elif isinstance(entry, dict):
                specs.append(
                    SqliteDatabaseSpec(
                        label=label,
                        container_path=str(Path(str(entry["path"])).resolve()),
                        host_path=str(entry["host_path"]) if entry.get("host_path") else None,
                    )
                )
            else:
                raise ValueError(f"Invalid sqlite database entry for {label!r}")
        return tuple(specs)
    return ()


def _sqlite_skip_paths(db_paths: tuple[Path, ...]) -> frozenset[Path]:
    """Return resolved paths of live SQLite DBs and WAL/SHM/journal files to skip in dir tars."""
    skips: set[Path] = set()
    for p in db_paths:
        resolved = p.resolve()
        skips.add(resolved)
        for suffix in ("-wal", "-shm", "-journal"):
            skips.add(Path(f"{resolved}{suffix}"))
    return frozenset(skips)


def _check_one_sqlite(db_path: Path) -> bool:
    if not db_path.is_file():
        return False
    uri = f"file:{quote(str(db_path))}?mode=ro"
    try:
        with sqlite3.connect(uri, uri=True, timeout=5.0) as conn:
            row = conn.execute("PRAGMA quick_check;").fetchone()
            return bool(row and row[0] == "ok")
    except sqlite3.OperationalError:
        # Read-only bind mounts with active WAL cannot create/mmap -shm in place; check via temp copy.
        try:
            with tempfile.TemporaryDirectory(prefix=".hb-sqlite-check-") as tmp:
                staged = _copy_readonly_wal_sqlite(db_path, Path(tmp))
                with sqlite3.connect(str(staged), timeout=5.0) as conn:
                    row = conn.execute("PRAGMA quick_check;").fetchone()
                    return bool(row and row[0] == "ok")
        except (OSError, RuntimeError, sqlite3.Error):
            return False
    except sqlite3.Error:
        return False


def _backup_one_sqlite(db_path: Path, snap_path: Path, work_path: Path) -> None:
    if not db_path.is_file():
        raise RuntimeError(f"SQLite database file missing: {db_path.name}")
    uri = f"file:{quote(str(db_path))}?mode=ro"
    try:
        src = sqlite3.connect(uri, uri=True, timeout=30.0)
        try:
            dst = sqlite3.connect(str(snap_path))
            try:
                src.backup(dst)
                row = dst.execute("PRAGMA integrity_check;").fetchone()
                if not row or row[0] != "ok":
                    raise RuntimeError("SQLite snapshot failed integrity_check")
            finally:
                dst.close()
        finally:
            src.close()
    except sqlite3.OperationalError:
        # Read-only bind mount with WAL: copy DB + WAL + SHM stably into scratch, then backup().
        if snap_path.exists():
            snap_path.unlink()
        staged = _copy_readonly_wal_sqlite(db_path, work_path)
        src2 = sqlite3.connect(str(staged), timeout=30.0)
        dst2 = sqlite3.connect(str(snap_path))
        try:
            src2.backup(dst2)
            row = dst2.execute("PRAGMA integrity_check;").fetchone()
            if not row or row[0] != "ok":
                raise RuntimeError("SQLite snapshot failed integrity_check")
        finally:
            dst2.close()
            src2.close()


def _check_sqlite_and_dirs(
    sqlite_cfg: dict[str, Any], directories: tuple[DirectorySpec, ...]
) -> bool:
    if not _check_directories(directories):
        return False
    multi = _parse_sqlite_databases(sqlite_cfg)
    if multi:
        return all(_check_one_sqlite(Path(db.container_path)) for db in multi)
    return _check_one_sqlite(Path(str(sqlite_cfg["path"])).resolve())


def _export_sqlite_and_dirs_to_file(
    sqlite_cfg: dict[str, Any], directories: tuple[DirectorySpec, ...], dest_file: Path
) -> None:
    multi = _parse_sqlite_databases(sqlite_cfg)
    with tempfile.TemporaryDirectory(dir=dest_file.parent, prefix=".sqlite-") as work:
        work_path = Path(work)
        if multi:
            db_paths = tuple(Path(db.container_path) for db in multi)
            snaps: list[tuple[str, Path]] = []
            for idx, db in enumerate(multi):
                db_work = work_path / f"db_{idx}"
                db_work.mkdir()
                snap = db_work / f"{db.label}.sqlite"
                _backup_one_sqlite(Path(db.container_path), snap, db_work)
                snaps.append((f"databases/{db.label}.sqlite", snap))
            with tarfile.open(dest_file, mode="w:gz") as tar:
                for arcname, snap in snaps:
                    tar.add(snap, arcname=arcname, recursive=False)
                _add_directories_to_tar(tar, directories, skip_paths=_sqlite_skip_paths(db_paths))
        else:
            db_path = Path(str(sqlite_cfg["path"])).resolve()
            snap_path = work_path / "database.sqlite"
            _backup_one_sqlite(db_path, snap_path, work_path)
            with tarfile.open(dest_file, mode="w:gz") as tar:
                tar.add(snap_path, arcname="database.sqlite", recursive=False)
                _add_directories_to_tar(tar, directories, skip_paths=_sqlite_skip_paths((db_path,)))


# ---------------------------------------------------------------------------
# 4. Directories-only tar.gz (+ pre-exported export_path)
# ---------------------------------------------------------------------------
def _export_dirs_to_file(directories: tuple[DirectorySpec, ...], dest_file: Path) -> None:
    if not directories:
        raise ValueError("No directories configured")
    with tarfile.open(dest_file, mode="w:gz") as tar:
        _add_directories_to_tar(tar, directories)


def _export_path_to_file(export_path: Path, dest_file: Path) -> None:
    if not export_path.is_file() or export_path.stat().st_size <= 0:
        raise RuntimeError("Export file missing or empty")
    shutil.copyfile(export_path, dest_file)


def load_worker_profiles(profiles_file: Path, *, worker_id: str = "local") -> list[LocalProfile]:
    """Load approved host-local export profiles from a JSON file (no arbitrary commands)."""
    raw = json.loads(profiles_file.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Worker profiles file must contain a JSON array")
    loaded: list[LocalProfile] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Invalid worker profile entry")
        profile = ReportedProfile.model_validate(
            {
                "profile_id": item["profile_id"],
                "service_id": item["service_id"],
                "source_id": item["source_id"],
                "plugin_name": item["plugin_name"],
                "display_name": item["display_name"],
                "tier": item.get("tier", "work"),
                "scope_summary": item["scope_summary"],
                "exclusions_summary": item.get("exclusions_summary", ""),
                "recovery_note": item.get("recovery_note", ""),
            }
        )
        barrier_raw = item.get("barrier_dir")
        barrier_dir = Path(barrier_raw).resolve() if barrier_raw else None
        consistency: ConsistencyMethod = (
            "writer_barrier" if barrier_dir is not None else "online_dump"
        )
        source = ExportSource(
            source_id=profile.source_id,
            service=item["plugin_name"],
            version=str(item["version"]),
            consistency=consistency,
        )
        directories = _parse_directories(item.get("directories"))

        if "mysql" in item:
            mysql_cfg = item["mysql"]
            if not isinstance(mysql_cfg, dict):
                raise ValueError("mysql profile block must be an object")
            spec = RecoverySpec(
                capture_kind="mysql",
                service_id=str(profile.service_id),
                profile_id=profile.profile_id,
                display_name=profile.display_name,
                worker_id=worker_id,
                version=source.version,
                scope_summary=profile.scope_summary,
                exclusions_summary=profile.exclusions_summary,
                recovery_note=profile.recovery_note,
                db_host=str(mysql_cfg["host"]),
                db_port=int(mysql_cfg.get("port", 3306)),
                db_name=str(mysql_cfg["database"]),
                db_user=str(mysql_cfg["user"]),
                db_format="sql",
                directories=directories,
            )
            loaded.append(
                LocalExportProfile(
                    profile=profile,
                    source=source,
                    export_to_file=lambda dst, m=mysql_cfg, d=directories: _export_mysql_and_dirs_to_file(m, d, dst),  # type: ignore[misc]
                    check=lambda m=mysql_cfg, d=directories: _check_mysql_and_dirs(m, d),  # type: ignore[misc]
                    barrier_dir=barrier_dir,
                    recovery_spec=spec,
                )
            )
            continue

        if "postgres" in item:
            pg_cfg = item["postgres"]
            if not isinstance(pg_cfg, dict):
                raise ValueError("postgres profile block must be an object")
            pg_fmt = str(pg_cfg.get("format", "sql")).lower()
            spec = RecoverySpec(
                capture_kind="postgres",
                service_id=str(profile.service_id),
                profile_id=profile.profile_id,
                display_name=profile.display_name,
                worker_id=worker_id,
                version=source.version,
                scope_summary=profile.scope_summary,
                exclusions_summary=profile.exclusions_summary,
                recovery_note=profile.recovery_note,
                db_host=str(pg_cfg["host"]),
                db_port=int(pg_cfg.get("port", 5432)),
                db_name=str(pg_cfg["database"]),
                db_user=str(pg_cfg["user"]),
                db_format=pg_fmt,
                directories=directories,
            )
            loaded.append(
                LocalExportProfile(
                    profile=profile,
                    source=source,
                    export_to_file=lambda dst, p=pg_cfg, d=directories: _export_postgres_and_dirs_to_file(p, d, dst),  # type: ignore[misc]
                    check=lambda p=pg_cfg, d=directories: _check_postgres_and_dirs(p, d),  # type: ignore[misc]
                    barrier_dir=barrier_dir,
                    recovery_spec=spec,
                )
            )
            continue

        if "sqlite" in item:
            sq_cfg = item["sqlite"]
            if not isinstance(sq_cfg, dict):
                raise ValueError("sqlite profile block must be an object")
            multi_dbs = _parse_sqlite_databases(sq_cfg)
            spec = RecoverySpec(
                capture_kind="sqlite",
                service_id=str(profile.service_id),
                profile_id=profile.profile_id,
                display_name=profile.display_name,
                worker_id=worker_id,
                version=source.version,
                scope_summary=profile.scope_summary,
                exclusions_summary=profile.exclusions_summary,
                recovery_note=profile.recovery_note,
                db_format="sqlite",
                sqlite_container_path=(
                    None if multi_dbs else str(Path(str(sq_cfg["path"])).resolve())
                ),
                sqlite_host_path=(
                    None
                    if multi_dbs
                    else (str(sq_cfg["host_path"]) if sq_cfg.get("host_path") else None)
                ),
                sqlite_databases=multi_dbs,
                directories=directories,
            )
            loaded.append(
                LocalExportProfile(
                    profile=profile,
                    source=source,
                    export_to_file=lambda dst, s=sq_cfg, d=directories: _export_sqlite_and_dirs_to_file(s, d, dst),  # type: ignore[misc]
                    check=lambda s=sq_cfg, d=directories: _check_sqlite_and_dirs(s, d),  # type: ignore[misc]
                    barrier_dir=barrier_dir,
                    recovery_spec=spec,
                )
            )
            continue

        if "servarr" in item:
            sv_cfg = item["servarr"]
            if not isinstance(sv_cfg, dict):
                raise ValueError("servarr profile block must be an object")
            spec = RecoverySpec(
                capture_kind="servarr",
                service_id=str(profile.service_id),
                profile_id=profile.profile_id,
                display_name=profile.display_name,
                worker_id=worker_id,
                version=source.version,
                scope_summary=profile.scope_summary,
                exclusions_summary=profile.exclusions_summary,
                recovery_note=profile.recovery_note,
                native_host_path=(
                    str(sv_cfg["host_config_path"]) if sv_cfg.get("host_config_path") else None
                ),
            )
            loaded.append(
                LocalExportProfile(
                    profile=profile,
                    source=source,
                    export_to_file=lambda dst, c=sv_cfg: export_servarr_to_file(c, dst),  # type: ignore[misc]
                    check=lambda c=sv_cfg: check_servarr(c),  # type: ignore[misc]
                    barrier_dir=barrier_dir,
                    recovery_spec=spec,
                )
            )
            continue

        if "bazarr" in item:
            bz_cfg = item["bazarr"]
            if not isinstance(bz_cfg, dict):
                raise ValueError("bazarr profile block must be an object")
            spec = RecoverySpec(
                capture_kind="bazarr",
                service_id=str(profile.service_id),
                profile_id=profile.profile_id,
                display_name=profile.display_name,
                worker_id=worker_id,
                version=source.version,
                scope_summary=profile.scope_summary,
                exclusions_summary=profile.exclusions_summary,
                recovery_note=profile.recovery_note,
                native_host_path=(
                    str(bz_cfg["host_config_path"]) if bz_cfg.get("host_config_path") else None
                ),
            )
            loaded.append(
                LocalExportProfile(
                    profile=profile,
                    source=source,
                    export_to_file=lambda dst, c=bz_cfg: export_bazarr_to_file(c, dst),  # type: ignore[misc]
                    check=lambda c=bz_cfg: check_bazarr(c),  # type: ignore[misc]
                    barrier_dir=barrier_dir,
                    recovery_spec=spec,
                )
            )
            continue

        if "jellyfin" in item:
            jf_cfg = item["jellyfin"]
            if not isinstance(jf_cfg, dict):
                raise ValueError("jellyfin profile block must be an object")
            spec = RecoverySpec(
                capture_kind="jellyfin",
                service_id=str(profile.service_id),
                profile_id=profile.profile_id,
                display_name=profile.display_name,
                worker_id=worker_id,
                version=source.version,
                scope_summary=profile.scope_summary,
                exclusions_summary=profile.exclusions_summary,
                recovery_note=profile.recovery_note,
                native_host_path=(
                    str(jf_cfg["host_backup_path"]) if jf_cfg.get("host_backup_path") else None
                ),
            )
            loaded.append(
                LocalExportProfile(
                    profile=profile,
                    source=source,
                    export_to_file=lambda dst, c=jf_cfg: export_jellyfin_to_file(c, dst),  # type: ignore[misc]
                    check=lambda c=jf_cfg: check_jellyfin(c),  # type: ignore[misc]
                    barrier_dir=barrier_dir,
                    recovery_spec=spec,
                )
            )
            continue

        if "pihole" in item:
            ph_cfg = item["pihole"]
            if not isinstance(ph_cfg, dict):
                raise ValueError("pihole profile block must be an object")
            spec = RecoverySpec(
                capture_kind="pihole",
                service_id=str(profile.service_id),
                profile_id=profile.profile_id,
                display_name=profile.display_name,
                worker_id=worker_id,
                version=source.version,
                scope_summary=profile.scope_summary,
                exclusions_summary=profile.exclusions_summary,
                recovery_note=profile.recovery_note,
            )
            loaded.append(
                LocalExportProfile(
                    profile=profile,
                    source=source,
                    export_to_file=lambda dst, c=ph_cfg: export_pihole_to_file(c, dst),  # type: ignore[misc]
                    check=lambda c=ph_cfg: check_pihole(c),  # type: ignore[misc]
                    barrier_dir=barrier_dir,
                    recovery_spec=spec,
                )
            )
            continue

        if "termix" in item:
            tx_cfg = item["termix"]
            if not isinstance(tx_cfg, dict):
                raise ValueError("termix profile block must be an object")
            tx_dir = Path(str(tx_cfg["data_dir"])).resolve()
            tx_skips = frozenset(
                {
                    (tx_dir / ".env").resolve(),
                    (tx_dir / "db.sqlite.encrypted").resolve(),
                    (tx_dir / ".opk" / "config.yml").resolve(),
                }
            )
            spec = RecoverySpec(
                capture_kind="termix",
                service_id=str(profile.service_id),
                profile_id=profile.profile_id,
                display_name=profile.display_name,
                worker_id=worker_id,
                version=source.version,
                scope_summary=profile.scope_summary,
                exclusions_summary=profile.exclusions_summary,
                recovery_note=profile.recovery_note,
                native_host_path=(
                    str(tx_cfg["host_data_path"]) if tx_cfg.get("host_data_path") else None
                ),
                directories=directories,
            )
            loaded.append(
                LocalExportProfile(
                    profile=profile,
                    source=source,
                    export_to_file=lambda dst, c=tx_cfg, d=directories, s=tx_skips: export_termix_to_file(  # type: ignore[misc]
                        c,
                        d,
                        dst,
                        lambda tar, dirs: _add_directories_to_tar(tar, dirs, skip_paths=s),
                    ),
                    check=lambda c=tx_cfg, d=directories: check_termix(c) and _check_directories(d),  # type: ignore[misc]
                    barrier_dir=barrier_dir,
                    recovery_spec=spec,
                )
            )
            continue

        if directories and "export_path" not in item:
            spec = RecoverySpec(
                capture_kind="directories",
                service_id=str(profile.service_id),
                profile_id=profile.profile_id,
                display_name=profile.display_name,
                worker_id=worker_id,
                version=source.version,
                scope_summary=profile.scope_summary,
                exclusions_summary=profile.exclusions_summary,
                recovery_note=profile.recovery_note,
                directories=directories,
            )
            loaded.append(
                LocalExportProfile(
                    profile=profile,
                    source=source,
                    export_to_file=lambda dst, d=directories: _export_dirs_to_file(d, dst),  # type: ignore[misc]
                    check=lambda d=directories: _check_directories(d),  # type: ignore[misc]
                    barrier_dir=barrier_dir,
                    recovery_spec=spec,
                )
            )
            continue

        export_path = Path(item["export_path"]).resolve()
        capture_kind: CaptureKind = "export_path"
        spec = RecoverySpec(
            capture_kind=capture_kind,
            service_id=str(profile.service_id),
            profile_id=profile.profile_id,
            display_name=profile.display_name,
            worker_id=worker_id,
            version=source.version,
            scope_summary=profile.scope_summary,
            exclusions_summary=profile.exclusions_summary,
            recovery_note=profile.recovery_note,
        )
        loaded.append(
            LocalExportProfile(
                profile=profile,
                source=source,
                export_to_file=lambda dst, p=export_path: _export_path_to_file(p, dst),  # type: ignore[misc]
                check=lambda p=export_path: p.is_file(),  # type: ignore[misc]
                barrier_dir=barrier_dir,
                recovery_spec=spec,
            )
        )
    return loaded


def import_receipt_file(db_path: Path, receipt_path: Path) -> str:
    """Validate and record a trusted local isolated restore-drill receipt."""
    raw = receipt_path.read_text(encoding="utf-8")
    receipt = RestoreReceipt.model_validate_json(raw)
    catalog = ServerCatalog(db_path)
    attempt = catalog.import_restore_receipt(receipt)
    return (
        f"Recorded restore proof {receipt.receipt_id} for service {attempt.service_id} "
        f"(snapshot {attempt.snapshot_id})."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="homelab-backup", description="Homelab Backup CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    server_cmd = sub.add_parser("server", help="Run the central control server")
    server_cmd.add_argument("--db", type=Path, required=True, help="Path to SQLite catalog")
    server_cmd.add_argument("--host", default="127.0.0.1")
    server_cmd.add_argument("--port", type=int, default=8080)
    server_cmd.add_argument("--offline-seconds", type=int, default=90)

    worker_cmd = sub.add_parser("worker", help="Run an autonomous local backup worker")
    worker_cmd.add_argument("--worker-id", required=True, help="Stable worker host ID")
    worker_cmd.add_argument("--server-url", required=True, help="Central server HTTPS URL")
    worker_cmd.add_argument("--token-file", type=Path, required=True, help="Worker bearer token")
    worker_cmd.add_argument("--state-dir", type=Path, required=True, help="Local worker state dir")
    worker_cmd.add_argument("--scratch-dir", type=Path, required=True, help="Private scratch dir")
    worker_cmd.add_argument("--scratch-marker", type=UUID, required=True)
    worker_cmd.add_argument(
        "--profiles-file", type=Path, required=True, help="Approved local profiles JSON"
    )
    worker_cmd.add_argument("--repository", required=True, help="Local path or rest:https:// URL")
    worker_cmd.add_argument("--repository-id", required=True, help="Expected 64-hex repository ID")
    worker_cmd.add_argument("--password-file", type=Path, required=True)
    worker_cmd.add_argument("--restic-binary", type=Path, default=Path("/usr/local/bin/restic"))
    worker_cmd.add_argument("--cacert", type=Path, default=None)
    worker_cmd.add_argument("--storage-credentials-file", type=Path, default=None)
    worker_cmd.add_argument("--sync-interval", type=float, default=15.0)
    worker_cmd.add_argument("--once", action="store_true", help="Run one sync round and exit")

    receipt_cmd = sub.add_parser(
        "import-receipt", help="Import a trusted local restore-drill receipt into the catalog"
    )
    receipt_cmd.add_argument("--db", type=Path, required=True, help="Path to SQLite catalog")
    receipt_cmd.add_argument(
        "--receipt", type=Path, required=True, help="Path to restore drill receipt JSON"
    )

    args = parser.parse_args(argv)
    if args.command == "server":
        import uvicorn

        app = create_server_app(args.db, worker_offline_seconds=args.offline_seconds)
        uvicorn.run(app, host=args.host, port=args.port, access_log=False)
        return 0

    if args.command == "worker":
        token = args.token_file.read_text(encoding="ascii").strip()
        profiles = load_worker_profiles(args.profiles_file, worker_id=args.worker_id)
        repo: Path | str = (
            args.repository if args.repository.startswith("rest:") else Path(args.repository)
        )
        # Defer remote identity check to per-attempt execution so a temporary storage outage
        # never prevents worker startup or local schedule loading.
        store = Store(
            repo,
            args.password_file,
            args.repository_id,
            args.restic_binary,
            cacert=args.cacert,
            credentials_file=args.storage_credentials_file,
            verify_on_init=False,
            timeout_seconds=1800.0,
        )
        worker = LocalWorker(
            worker_id=args.worker_id,
            state_dir=args.state_dir,
            scratch_dir=args.scratch_dir,
            scratch_marker=args.scratch_marker,
            store=store,
            profiles=profiles,
            server_url=args.server_url,
            token=token,
            ca_bundle=args.cacert,
        )
        if args.once:
            worker.sync_once(execute_requests=True)
            return 0
        running = {"flag": True}

        def _stop(_signum: int, _frame: object) -> None:
            running["flag"] = False

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        worker.start_scheduler(sync_interval_seconds=args.sync_interval)
        try:
            while running["flag"]:
                time.sleep(0.5)
        finally:
            worker.stop_scheduler()
        return 0

    if args.command == "import-receipt":
        try:
            summary = import_receipt_file(args.db, args.receipt)
        except (OSError, ValueError, ReceiptMismatchError) as exc:
            print(f"Receipt rejected: {exc}")
            return 2
        print(summary)
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
