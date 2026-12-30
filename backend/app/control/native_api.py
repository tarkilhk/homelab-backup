"""Version-resilient native backup API and encrypted-DB capture adapters for worker profiles.

Supports applications that expose official backup APIs or specialized encrypted SQLite envelopes:
- `servarr`  (Radarr, Sonarr, Lidarr, Prowlarr, Readarr)
- `bazarr`   (Bazarr)
- `jellyfin` (Jellyfin 10.11+ Backup API)
- `pihole`   (Pi-hole v6 Teleporter API)
- `termix`   (Termix v2 AES-256-GCM encrypted SQLite envelope)

Every adapter validates archive/database integrity before handing the file to LocalWorker's
existing scratch staging, restic upload, SHA-256 readback, and RECOVERY.txt pipeline.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Callable
from xml.etree import ElementTree

import httpx
import yaml
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

try:
    import pysqlite3 as sqlite3  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover - fallback when pysqlite3-binary is absent
    import sqlite3  # type: ignore[no-redef]

from .recovery_manual import DirectorySpec

logger = logging.getLogger(__name__)

_MAX_ZIP_EXTRACT_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB safety cap per extracted DB
_MAX_ENV_BYTES = 256 * 1024
_MAX_ENVELOPE_METADATA_BYTES = 64 * 1024
_DATABASE_KEY_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def read_secret_value(secret_file: Path, env_key: str | None = None) -> str:
    """Read a raw secret file or extract `KEY=VALUE` from an env file without logging it."""
    raw = secret_file.read_text(encoding="utf-8")
    if not env_key:
        value = raw.strip()
        if not value:
            raise ValueError("Empty secret file")
        return value
    prefix = f"{env_key}="
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith(prefix):
            val = stripped[len(prefix) :].strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
                val = val[1:-1]
            if not val:
                raise ValueError(f"Empty {env_key} in secret file")
            return val
    raise ValueError(f"Missing {env_key} in secret file")


def _redact(text: str, secret: str) -> str:
    if secret and len(secret) >= 3:
        text = text.replace(secret, "[REDACTED]")
    return " ".join(text.split())[:300]


def _client_verify(cfg: dict[str, Any]) -> bool | str:
    ca_bundle = cfg.get("ca_bundle")
    if ca_bundle:
        return str(Path(str(ca_bundle)).resolve())
    return bool(cfg.get("verify_tls", True))


def _check_sqlite_integrity(db_path: Path) -> None:
    uri = f"file:{db_path.as_posix()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=30.0)
        try:
            row = conn.execute("PRAGMA integrity_check;").fetchone()
            if not row or row[0] != "ok":
                raise RuntimeError(f"SQLite integrity check failed for {db_path.name}")
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise RuntimeError(f"SQLite integrity check failed for {db_path.name}") from exc


def _copy_stable_file(src: Path, dst: Path, *, attempts: int = 60, delay: float = 0.5) -> None:
    """Copy a regular non-symlink file once size & mtime stabilize across two observations."""
    for _ in range(attempts):
        if src.is_symlink() or not src.is_file():
            raise RuntimeError(f"Expected regular non-symlink backup file: {src.name}")
        st1 = src.stat()
        if st1.st_size <= 0:
            time.sleep(delay)
            continue
        time.sleep(delay)
        st2 = src.stat()
        if st1.st_size == st2.st_size and st1.st_mtime_ns == st2.st_mtime_ns:
            shutil.copyfile(src, dst)
            st3 = src.stat()
            if st2.st_size == st3.st_size and st2.st_mtime_ns == st3.st_mtime_ns:
                return
    raise RuntimeError(f"Backup file did not stabilize: {src.name}")


def _try_copy_local_backup(local_candidate: Path | None, dest_file: Path) -> bool:
    """Attempt to copy a local backup archive; return False if absent or unreadable (PermissionError)."""
    if local_candidate is None:
        return False
    try:
        if not local_candidate.exists():
            return False
        _copy_stable_file(local_candidate, dest_file)
        return True
    except PermissionError:
        logger.info(
            "Local backup file %s is not readable (PermissionError); falling back to HTTP API download",
            local_candidate.name,
        )
        return False


def _validate_zip_archive(
    zip_path: Path,
    *,
    label: str,
    required_members: tuple[str, ...] = (),
    require_sqlite: bool = False,
    sqlite_prefix: str = "",
    scratch_parent: Path,
) -> None:
    """Validate ZIP readability, required members, and SQLite PRAGMA integrity_check on DBs."""
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
            if not infos or zf.testzip() is not None:
                raise RuntimeError(f"{label} backup is not a valid ZIP archive")
            normalized: dict[str, zipfile.ZipInfo] = {}
            for info in infos:
                clean = info.filename.lstrip("/")
                if ".." in Path(clean).parts:
                    raise RuntimeError(f"{label} backup contains unsafe path traversal entry")
                normalized[clean.lower()] = info

            for req in required_members:
                if req.lower() not in normalized:
                    raise RuntimeError(f"{label} backup is missing required entry: {req}")

            db_infos = [
                info
                for name, info in normalized.items()
                if not info.is_dir()
                and name.endswith((".db", ".sqlite", ".sqlite3"))
                and (not sqlite_prefix or name.startswith(sqlite_prefix.lower()))
            ]
            if require_sqlite and not db_infos:
                raise RuntimeError(f"{label} backup is missing SQLite database content")

            if db_infos:
                with tempfile.TemporaryDirectory(dir=scratch_parent, prefix=".zipdb-") as work:
                    work_dir = Path(work)
                    for idx, info in enumerate(db_infos):
                        if info.file_size > _MAX_ZIP_EXTRACT_BYTES:
                            raise RuntimeError(f"{label} SQLite entry exceeds size limit")
                        extracted = work_dir / f"db_{idx}.sqlite"
                        with zf.open(info, "r") as src_f, extracted.open("wb") as out_f:
                            shutil.copyfileobj(src_f, out_f, length=1024 * 1024)
                        _check_sqlite_integrity(extracted)
    except (zipfile.BadZipFile, OSError) as exc:
        raise RuntimeError(f"{label} backup ZIP validation failed: {exc}") from exc


# ---------------------------------------------------------------------------
# 1. Servarr (Radarr, Sonarr, Lidarr, Prowlarr, Readarr)
# ---------------------------------------------------------------------------
def _read_servarr_api_key(cfg: dict[str, Any]) -> str:
    if cfg.get("api_key_file"):
        return read_secret_value(
            Path(str(cfg["api_key_file"])).resolve(),
            str(cfg["api_key_key"]) if cfg.get("api_key_key") else None,
        )
    if cfg.get("config_xml"):
        xml_path = Path(str(cfg["config_xml"])).resolve()
        root = ElementTree.fromstring(xml_path.read_text(encoding="utf-8"))
        node = root.find("ApiKey")
        if node is None or not (node.text and node.text.strip()):
            raise ValueError("Missing <ApiKey> in Servarr config.xml")
        return node.text.strip()
    raise ValueError("Servarr config requires either api_key_file or config_xml")


def _servarr_urls(cfg: dict[str, Any]) -> tuple[str, str]:
    base_url = str(cfg["base_url"]).rstrip("/")
    api_prefix = "/" + str(cfg.get("api_prefix", "/api/v3")).strip("/")
    return base_url, api_prefix


def check_servarr(cfg: dict[str, Any]) -> bool:
    try:
        api_key = _read_servarr_api_key(cfg)
        base_url, api_prefix = _servarr_urls(cfg)
        with httpx.Client(
            timeout=15.0, follow_redirects=False, verify=_client_verify(cfg)
        ) as client:
            resp = client.get(
                f"{base_url}{api_prefix}/system/status", headers={"X-Api-Key": api_key}
            )
            if resp.status_code != 200:
                return False
            data = resp.json()
            return isinstance(data, dict) and bool(data.get("version"))
    except Exception:
        return False


def export_servarr_to_file(cfg: dict[str, Any], dest_file: Path) -> None:
    api_key = _read_servarr_api_key(cfg)
    base_url, api_prefix = _servarr_urls(cfg)
    headers = {"X-Api-Key": api_key}
    timeout = float(cfg.get("timeout_seconds", 300.0))
    poll_interval = float(cfg.get("poll_interval_seconds", 1.0))
    backup_dir = Path(str(cfg["backup_dir"])).resolve() if cfg.get("backup_dir") else None
    cleanup_manual = bool(cfg.get("cleanup_manual", True))

    list_url = f"{base_url}{api_prefix}/system/backup"
    command_url = f"{base_url}{api_prefix}/command"

    try:
        with httpx.Client(
            timeout=30.0, follow_redirects=False, verify=_client_verify(cfg)
        ) as client:
            baseline_resp = client.get(list_url, headers=headers)
            baseline_resp.raise_for_status()
            baseline_raw = baseline_resp.json()
            if not isinstance(baseline_raw, list):
                raise RuntimeError("Servarr backup list response is not a JSON array")
            known_ids = {
                item.get("id")
                for item in baseline_raw
                if isinstance(item, dict) and item.get("type") == "manual"
            }
            known_names = {
                str(item.get("name"))
                for item in baseline_raw
                if isinstance(item, dict) and item.get("type") == "manual"
            }

            trigger = client.post(
                command_url,
                headers={**headers, "Content-Type": "application/json"},
                json={"name": "Backup"},
            )
            trigger.raise_for_status()
            trigger_data = trigger.json()
            cmd_id = trigger_data.get("id") if isinstance(trigger_data, dict) else None
            if isinstance(cmd_id, bool) or not isinstance(cmd_id, int):
                raise RuntimeError("Servarr did not return a backup command ID")

            deadline = time.monotonic() + timeout
            while True:
                st_resp = client.get(f"{command_url}/{cmd_id}", headers=headers)
                st_resp.raise_for_status()
                cmd = st_resp.json()
                status = str(cmd.get("status", "")).lower()
                result = str(cmd.get("result", "")).lower()
                if status == "completed":
                    if result and result not in {"successful", "unknown"}:
                        raise RuntimeError(f"Servarr backup command ended with result={result}")
                    break
                if status in {"failed", "aborted", "cancelled", "orphaned"}:
                    raise RuntimeError(f"Servarr backup command ended with status={status}")
                if time.monotonic() >= deadline:
                    raise RuntimeError("Servarr backup command timed out")
                time.sleep(poll_interval)

            chosen: dict[str, Any] | None = None
            while chosen is None:
                after_resp = client.get(list_url, headers=headers)
                after_resp.raise_for_status()
                after_raw = after_resp.json()
                if isinstance(after_raw, list):
                    candidates = [
                        item
                        for item in after_raw
                        if isinstance(item, dict)
                        and item.get("type") == "manual"
                        and (
                            item.get("id") not in known_ids
                            or str(item.get("name")) not in known_names
                        )
                    ]
                    if candidates:
                        # Pick newest candidate by time/id
                        candidates.sort(
                            key=lambda x: (str(x.get("time", "")), int(x.get("id", 0))),
                            reverse=True,
                        )
                        chosen = candidates[0]
                        break
                if time.monotonic() >= deadline:
                    raise RuntimeError("Servarr manual backup archive did not appear in API list")
                time.sleep(poll_interval)

            backup_name = str(chosen.get("name", ""))
            backup_path_rel = str(chosen.get("path", ""))
            if not backup_name or "/" in backup_name or "\\" in backup_name or ".." in backup_name:
                raise RuntimeError("Servarr returned an invalid backup filename")

            local_candidate = (backup_dir / backup_name) if backup_dir is not None else None
            if not _try_copy_local_backup(local_candidate, dest_file):
                if not backup_path_rel.startswith("/"):
                    raise RuntimeError("Servarr backup item missing download path")
                with client.stream(
                    "GET",
                    f"{base_url}{backup_path_rel}",
                    headers={**headers, "Accept": "application/zip, application/octet-stream"},
                    timeout=timeout,
                ) as dl:
                    dl.raise_for_status()
                    with dest_file.open("wb") as out_f:
                        for chunk in dl.iter_bytes(chunk_size=1024 * 1024):
                            out_f.write(chunk)

            _validate_zip_archive(
                dest_file,
                label="Servarr",
                required_members=("config.xml",),
                require_sqlite=True,
                scratch_parent=dest_file.parent,
            )

            if cleanup_manual and isinstance(chosen.get("id"), int):
                try:
                    del_resp = client.delete(f"{list_url}/{chosen['id']}", headers=headers)
                    if del_resp.status_code not in (200, 204):
                        logger.warning(
                            "Servarr manual backup cleanup returned HTTP %s", del_resp.status_code
                        )
                except httpx.HTTPError as exc:
                    logger.warning(
                        "Servarr manual backup cleanup failed: %s", _redact(str(exc), api_key)
                    )
    except httpx.HTTPError as exc:
        logger.warning("Servarr backup HTTP error: %s", _redact(str(exc), api_key))
        raise RuntimeError("Servarr native backup API request failed") from None


# ---------------------------------------------------------------------------
# 2. Bazarr
# ---------------------------------------------------------------------------
def _read_bazarr_api_key(cfg: dict[str, Any]) -> str:
    if cfg.get("api_key_file"):
        return read_secret_value(
            Path(str(cfg["api_key_file"])).resolve(),
            str(cfg["api_key_key"]) if cfg.get("api_key_key") else None,
        )
    if cfg.get("config_yaml"):
        yaml_path = Path(str(cfg["config_yaml"])).resolve()
        parsed = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        auth = parsed.get("auth") if isinstance(parsed, dict) else None
        key = auth.get("apikey") if isinstance(auth, dict) else None
        if not isinstance(key, str) or not key.strip():
            raise ValueError("Missing auth.apikey in Bazarr config.yaml")
        return key.strip()
    raise ValueError("Bazarr config requires either api_key_file or config_yaml")


def _parse_bazarr_backup_names(payload: Any) -> list[str]:
    items = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise RuntimeError("Unexpected Bazarr backups list response")
    names: list[str] = []
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("filename"), str):
            names.append(item["filename"])
        elif isinstance(item, str):
            names.append(item)
    return names


def check_bazarr(cfg: dict[str, Any]) -> bool:
    try:
        api_key = _read_bazarr_api_key(cfg)
        base_url = str(cfg["base_url"]).rstrip("/")
        headers = {"X-API-KEY": api_key}
        with httpx.Client(
            timeout=15.0, follow_redirects=False, verify=_client_verify(cfg)
        ) as client:
            st = client.get(f"{base_url}/api/system/status", headers=headers)
            bk = client.get(f"{base_url}/api/system/backups", headers=headers)
            return st.status_code == 200 and bk.status_code == 200
    except Exception:
        return False


def export_bazarr_to_file(cfg: dict[str, Any], dest_file: Path) -> None:
    api_key = _read_bazarr_api_key(cfg)
    base_url = str(cfg["base_url"]).rstrip("/")
    headers = {"X-API-KEY": api_key}
    timeout = float(cfg.get("timeout_seconds", 300.0))
    poll_interval = float(cfg.get("poll_interval_seconds", 1.0))
    backup_dir = Path(str(cfg["backup_dir"])).resolve() if cfg.get("backup_dir") else None
    cleanup_manual = bool(cfg.get("cleanup_manual", True))

    try:
        with httpx.Client(
            timeout=30.0, follow_redirects=False, verify=_client_verify(cfg)
        ) as client:
            base_resp = client.get(f"{base_url}/api/system/backups", headers=headers)
            base_resp.raise_for_status()
            baseline = set(_parse_bazarr_backup_names(base_resp.json()))

            trig = client.post(f"{base_url}/api/system/backups", headers=headers)
            if trig.status_code // 100 != 2:
                raise RuntimeError(f"Bazarr backup trigger returned HTTP {trig.status_code}")

            deadline = time.monotonic() + timeout
            new_name: str | None = None
            while new_name is None:
                after_resp = client.get(f"{base_url}/api/system/backups", headers=headers)
                after_resp.raise_for_status()
                after_names = _parse_bazarr_backup_names(after_resp.json())
                added = [n for n in after_names if n not in baseline and n.endswith(".zip")]
                if added:
                    added.sort(reverse=True)
                    new_name = added[0]
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError("Bazarr backup archive did not appear in API list")
                time.sleep(poll_interval)

            if "/" in new_name or "\\" in new_name or ".." in new_name:
                raise RuntimeError("Bazarr returned an invalid backup filename")

            local_candidate = (backup_dir / new_name) if backup_dir is not None else None
            if not _try_copy_local_backup(local_candidate, dest_file):
                # Bazarr writes large backup ZIPs asynchronously; retry briefly if download catches an in-flight write.
                last_err: Exception | None = None
                for attempt in range(5):
                    try:
                        with client.stream(
                            "GET",
                            f"{base_url}/system/backup/download/{new_name}",
                            headers=headers,
                            timeout=timeout,
                        ) as dl:
                            dl.raise_for_status()
                            with dest_file.open("wb") as out_f:
                                for chunk in dl.iter_bytes(chunk_size=1024 * 1024):
                                    out_f.write(chunk)
                        _validate_zip_archive(
                            dest_file,
                            label="Bazarr",
                            required_members=("config.yaml", "bazarr.db"),
                            require_sqlite=True,
                            scratch_parent=dest_file.parent,
                        )
                        last_err = None
                        break
                    except RuntimeError as exc:
                        last_err = exc
                        if attempt < 4:
                            time.sleep(2.0)
                if last_err is not None:
                    raise last_err
            else:
                _validate_zip_archive(
                    dest_file,
                    label="Bazarr",
                    required_members=("config.yaml", "bazarr.db"),
                    require_sqlite=True,
                    scratch_parent=dest_file.parent,
                )

            if cleanup_manual:
                try:
                    del_resp = client.request(
                        "DELETE",
                        f"{base_url}/api/system/backups",
                        headers=headers,
                        json={"filename": new_name},
                    )
                    if del_resp.status_code // 100 != 2:
                        logger.warning(
                            "Bazarr backup cleanup returned HTTP %s", del_resp.status_code
                        )
                except httpx.HTTPError as exc:
                    logger.warning("Bazarr backup cleanup failed: %s", _redact(str(exc), api_key))
    except httpx.HTTPError as exc:
        logger.warning("Bazarr backup HTTP error: %s", _redact(str(exc), api_key))
        raise RuntimeError("Bazarr native backup API request failed") from None


# ---------------------------------------------------------------------------
# 3. Jellyfin 10.11+ Backup API
# ---------------------------------------------------------------------------
def _jellyfin_headers(api_key: str) -> dict[str, str]:
    auth = (
        'MediaBrowser Client="homelab-backup", Device="backup-worker", '
        f'DeviceId="homelab-backup", Version="1", Token="{api_key}"'
    )
    return {"Authorization": auth}


def _read_jellyfin_api_key(cfg: dict[str, Any]) -> str:
    return read_secret_value(
        Path(str(cfg["api_key_file"])).resolve(),
        str(cfg["api_key_key"]) if cfg.get("api_key_key") else None,
    )


def check_jellyfin(cfg: dict[str, Any]) -> bool:
    try:
        api_key = _read_jellyfin_api_key(cfg)
        base_url = str(cfg["base_url"]).rstrip("/")
        backup_dir = Path(str(cfg["backup_dir"])).resolve()
        if not backup_dir.is_dir() and not backup_dir.parent.is_dir():
            return False
        with httpx.Client(
            timeout=15.0, follow_redirects=False, verify=_client_verify(cfg)
        ) as client:
            resp = client.get(f"{base_url}/System/Info", headers=_jellyfin_headers(api_key))
            if resp.status_code != 200:
                return False
            data = resp.json()
            return isinstance(data, dict) and bool(data.get("Version"))
    except Exception:
        return False


def export_jellyfin_to_file(cfg: dict[str, Any], dest_file: Path) -> None:
    api_key = _read_jellyfin_api_key(cfg)
    base_url = str(cfg["base_url"]).rstrip("/")
    backup_dir = Path(str(cfg["backup_dir"])).resolve()
    timeout = float(cfg.get("timeout_seconds", 300.0))
    cleanup_after_copy = bool(cfg.get("cleanup_after_copy", False))

    try:
        with httpx.Client(
            timeout=timeout, follow_redirects=False, verify=_client_verify(cfg)
        ) as client:
            resp = client.post(
                f"{base_url}/Backup/Create",
                headers={**_jellyfin_headers(api_key), "Content-Type": "application/json"},
                json={
                    "Database": True,
                    "Metadata": bool(cfg.get("include_metadata", False)),
                    "Subtitles": bool(cfg.get("include_subtitles", False)),
                    "Trickplay": bool(cfg.get("include_trickplay", False)),
                },
            )
            resp.raise_for_status()
            manifest = resp.json()
    except httpx.HTTPError as exc:
        logger.warning("Jellyfin backup HTTP error: %s", _redact(str(exc), api_key))
        raise RuntimeError("Jellyfin native backup API request failed") from None

    server_path = manifest.get("Path") if isinstance(manifest, dict) else None
    if not isinstance(server_path, str) or not server_path.strip():
        raise RuntimeError("Jellyfin backup API did not return an archive path")
    archive_name = Path(server_path).name
    if not archive_name or "/" in archive_name or ".." in archive_name:
        raise RuntimeError("Jellyfin returned an invalid archive filename")

    source_path = backup_dir / archive_name
    deadline = time.monotonic() + 30.0
    while not source_path.is_file():
        if time.monotonic() >= deadline:
            raise RuntimeError("Jellyfin backup archive did not appear in backup_dir")
        time.sleep(0.5)

    _copy_stable_file(source_path, dest_file)
    _validate_zip_archive(
        dest_file,
        label="Jellyfin",
        required_members=("manifest.json",),
        require_sqlite=False,  # Validates database/*.db via PRAGMA integrity_check when present (10.11/11.x)
        sqlite_prefix="database/",
        scratch_parent=dest_file.parent,
    )
    # Verify manifest.json (ServerVersion) AND require either database/*.db (10.11/11.x)
    # or valid non-empty JSON table dumps under database/*.json (Jellyfin 12.x).
    with zipfile.ZipFile(dest_file, "r") as zf:
        normalized = {
            info.filename.lstrip("/").lower(): info for info in zf.infolist() if not info.is_dir()
        }
        m_info = normalized["manifest.json"]
        m_data = json.loads(zf.read(m_info))
        if not isinstance(m_data, dict) or not m_data.get("ServerVersion"):
            raise RuntimeError("Jellyfin backup manifest.json is missing ServerVersion")

        has_db = any(
            name.startswith("database/") and name.endswith((".db", ".sqlite", ".sqlite3"))
            for name in normalized
        )
        if not has_db:
            json_tables = [
                (name, info)
                for name, info in normalized.items()
                if name.startswith("database/") and name.endswith(".json") and info.file_size > 0
            ]
            if not json_tables:
                raise RuntimeError("Jellyfin backup is missing database content")
            # Validate users.json when present, otherwise the smallest non-empty JSON table dump.
            preferred = [(n, i) for n, i in json_tables if n == "database/users.json"] or sorted(
                json_tables, key=lambda pair: pair[1].file_size
            )
            sample_name, sample_info = preferred[0]
            if sample_info.file_size > 16 * 1024 * 1024:
                raise RuntimeError(f"Jellyfin sample table {sample_name} exceeds validation limit")
            try:
                json.loads(zf.read(sample_info))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise RuntimeError(f"Jellyfin backup JSON table {sample_name} is invalid") from exc

    if cleanup_after_copy:
        try:
            source_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Jellyfin source archive cleanup skipped: %s", exc)


# ---------------------------------------------------------------------------
# 4. Pi-hole v6 Teleporter API
# ---------------------------------------------------------------------------
def _read_pihole_password(cfg: dict[str, Any]) -> str:
    return read_secret_value(
        Path(str(cfg["password_file"])).resolve(),
        str(cfg["password_key"]) if cfg.get("password_key") else None,
    )


def check_pihole(cfg: dict[str, Any]) -> bool:
    try:
        password = _read_pihole_password(cfg)
        base_url = str(cfg["base_url"]).rstrip("/")
        auth_url = f"{base_url}/api/auth"
        sid: str | None = None
        with httpx.Client(
            timeout=15.0, follow_redirects=False, verify=_client_verify(cfg)
        ) as client:
            try:
                resp = client.post(
                    auth_url,
                    json={"password": password},
                    headers={"Accept": "application/json"},
                )
                if resp.status_code // 100 != 2:
                    return False
                data = resp.json()
                session = data.get("session") if isinstance(data, dict) else None
                if not isinstance(session, dict) or session.get("valid") is not True:
                    return False
                sid = str(session.get("sid") or "")
                return bool(sid)
            finally:
                if sid:
                    try:
                        client.delete(auth_url, headers={"X-FTL-SID": sid})
                    except httpx.HTTPError:
                        pass
    except Exception:
        return False


def export_pihole_to_file(cfg: dict[str, Any], dest_file: Path) -> None:
    password = _read_pihole_password(cfg)
    base_url = str(cfg["base_url"]).rstrip("/")
    timeout = float(cfg.get("timeout_seconds", 60.0))
    auth_url = f"{base_url}/api/auth"
    teleporter_url = f"{base_url}/api/teleporter"
    sid: str | None = None

    try:
        with httpx.Client(
            timeout=timeout, follow_redirects=False, verify=_client_verify(cfg)
        ) as client:
            try:
                auth_resp = client.post(
                    auth_url,
                    json={"password": password},
                    headers={"Accept": "application/json"},
                )
                if auth_resp.status_code // 100 != 2:
                    raise RuntimeError(f"Pi-hole auth failed with HTTP {auth_resp.status_code}")
                data = auth_resp.json()
                session = data.get("session") if isinstance(data, dict) else None
                if not isinstance(session, dict) or session.get("valid") is not True:
                    raise RuntimeError("Pi-hole auth returned invalid session")
                sid = str(session.get("sid") or "")
                if not sid:
                    raise RuntimeError("Pi-hole auth missing session ID")

                with client.stream(
                    "GET",
                    teleporter_url,
                    headers={
                        "X-FTL-SID": sid,
                        "X-Requested-With": "XMLHttpRequest",
                        "Accept": "application/zip, application/octet-stream",
                    },
                ) as dl:
                    if dl.status_code // 100 != 2:
                        raise RuntimeError(
                            f"Pi-hole Teleporter export failed with HTTP {dl.status_code}"
                        )
                    with dest_file.open("wb") as out_f:
                        for chunk in dl.iter_bytes(chunk_size=1024 * 1024):
                            out_f.write(chunk)
            finally:
                if sid:
                    try:
                        client.delete(auth_url, headers={"X-FTL-SID": sid})
                    except httpx.HTTPError:
                        pass
    except httpx.HTTPError as exc:
        logger.warning("Pi-hole Teleporter HTTP error: %s", _redact(str(exc), password))
        raise RuntimeError("Pi-hole Teleporter API request failed") from None

    _validate_zip_archive(
        dest_file,
        label="Pi-hole Teleporter",
        required_members=("etc/pihole/pihole.toml",),
        require_sqlite=False,  # Validates gravity.db automatically when present
        scratch_parent=dest_file.parent,
    )


# ---------------------------------------------------------------------------
# 5. Termix v2 AES-256-GCM encrypted SQLite envelope
# ---------------------------------------------------------------------------
def _read_termix_db_key(env_path: Path) -> bytes:
    if env_path.stat().st_size > _MAX_ENV_BYTES:
        raise RuntimeError("Termix .env file is too large")
    raw = env_path.read_text(encoding="utf-8")
    values = [
        line.removeprefix("DATABASE_KEY=").strip()
        for line in raw.splitlines()
        if line.startswith("DATABASE_KEY=")
    ]
    if len(values) != 1 or not _DATABASE_KEY_RE.fullmatch(values[0]):
        raise RuntimeError("Termix DATABASE_KEY is missing or invalid in .env")
    return bytes.fromhex(values[0])


def _verify_termix_encrypted_db(enc_path: Path, key: bytes, work_dir: Path) -> None:
    """Decrypt Termix v2 AES-256-GCM envelope into a private temp file and run PRAGMA integrity_check."""
    decrypted = work_dir / "termix_check.sqlite"
    try:
        with enc_path.open("rb") as src:
            len_bytes = src.read(4)
            if len(len_bytes) != 4:
                raise RuntimeError("Termix encrypted DB envelope truncated")
            meta_len = int.from_bytes(len_bytes, "big")
            if meta_len <= 0 or meta_len > _MAX_ENVELOPE_METADATA_BYTES:
                raise RuntimeError("Termix encrypted DB metadata length invalid")
            meta = json.loads(src.read(meta_len))
            if not isinstance(meta, dict) or meta.get("algorithm") != "aes-256-gcm":
                raise RuntimeError("Unsupported Termix encrypted DB metadata")
            expected_size = 4 + meta_len + int(meta["dataSize"])
            if enc_path.stat().st_size != expected_size:
                raise RuntimeError("Termix encrypted DB size mismatch (possible torn write)")
            decryptor = Cipher(
                algorithms.AES(key),
                modes.GCM(bytes.fromhex(str(meta["iv"])), bytes.fromhex(str(meta["tag"]))),
            ).decryptor()
            fd = os.open(decrypted, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as dst:
                for chunk in iter(lambda: src.read(1024 * 1024), b""):
                    dst.write(decryptor.update(chunk))
                dst.write(decryptor.finalize())
        _check_sqlite_integrity(decrypted)
    except InvalidTag:
        raise RuntimeError("Termix encrypted DB failed AES-GCM authentication") from None
    finally:
        decrypted.unlink(missing_ok=True)


def check_termix(cfg: dict[str, Any]) -> bool:
    try:
        data_dir = Path(str(cfg["data_dir"])).resolve()
        env_path = data_dir / ".env"
        enc_path = data_dir / "db.sqlite.encrypted"
        if not (env_path.is_file() and not env_path.is_symlink()):
            return False
        if not (enc_path.is_file() and not enc_path.is_symlink()):
            return False
        _read_termix_db_key(env_path)
        return True
    except Exception:
        return False


def export_termix_to_file(
    cfg: dict[str, Any],
    directories: tuple[DirectorySpec, ...],
    dest_file: Path,
    add_dirs_fn: Callable[[tarfile.TarFile, tuple[DirectorySpec, ...]], None],
) -> None:
    data_dir = Path(str(cfg["data_dir"])).resolve()
    env_path = data_dir / ".env"
    enc_path = data_dir / "db.sqlite.encrypted"
    opk_cfg = data_dir / ".opk" / "config.yml"
    if not env_path.is_file() or not enc_path.is_file():
        raise RuntimeError("Termix .env or db.sqlite.encrypted missing")

    with tempfile.TemporaryDirectory(dir=dest_file.parent, prefix=".termix-") as work:
        work_dir = Path(work)
        staged_env = work_dir / ".env"
        staged_enc = work_dir / "db.sqlite.encrypted"
        _copy_stable_file(env_path, staged_env)
        _copy_stable_file(enc_path, staged_enc)
        key = _read_termix_db_key(staged_env)
        _verify_termix_encrypted_db(staged_enc, key, work_dir)

        with tarfile.open(dest_file, mode="w:gz") as tar:
            tar.add(staged_env, arcname="termix/.env", recursive=False)
            tar.add(staged_enc, arcname="termix/db.sqlite.encrypted", recursive=False)
            if opk_cfg.is_file() and not opk_cfg.is_symlink():
                staged_opk = work_dir / "config.yml"
                _copy_stable_file(opk_cfg, staged_opk)
                tar.add(staged_opk, arcname="termix/.opk/config.yml", recursive=False)
            if directories:
                add_dirs_fn(tar, directories)
