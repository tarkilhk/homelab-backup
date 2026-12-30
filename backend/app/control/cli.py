"""Minimal CLI for service-first server mode, worker mode, and trusted local receipt import."""

from __future__ import annotations

import argparse
import io
import json
import os
import signal
import subprocess
import tarfile
import time
from pathlib import Path
from typing import Any
from uuid import UUID

from app.primary.exporter import Source as ExportSource
from app.primary.restic import Store

from .catalog import ReceiptMismatchError, ServerCatalog
from .schemas import ReportedProfile, RestoreReceipt
from .server import create_server_app
from .worker import LocalExportProfile, LocalProfile, LocalWorker

_SUBPROCESS_PATH = "/usr/local/bin:/usr/bin:/bin"


def _read_secret_value(secret_file: Path, env_key: str | None = None) -> str:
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


def _mysql_env(password_file: Path, password_key: str | None) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", _SUBPROCESS_PATH),
        "MYSQL_PWD": _read_secret_value(password_file, password_key),
    }


def _check_mysql_and_dirs(mysql_cfg: dict[str, Any], directories: dict[str, Path]) -> bool:
    for path in directories.values():
        if not path.is_dir():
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


def _export_mysql_and_dirs(mysql_cfg: dict[str, Any], directories: dict[str, Path]) -> bytes:
    password_file = Path(str(mysql_cfg["password_file"])).resolve()
    password_key = str(mysql_cfg["password_key"]) if mysql_cfg.get("password_key") else None
    cmd = [
        "mysqldump",
        "--protocol=tcp",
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
    res = subprocess.run(
        cmd,
        env=_mysql_env(password_file, password_key),
        capture_output=True,
        timeout=180,
        check=False,
    )
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError("MySQL dump failed")
    sql_bytes = res.stdout

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        sql_info = tarfile.TarInfo(name="database.sql")
        sql_info.size = len(sql_bytes)
        sql_info.mode = 0o600
        tar.addfile(sql_info, io.BytesIO(sql_bytes))

        for label, root_dir in sorted(directories.items()):
            if not root_dir.is_dir():
                raise RuntimeError(f"Required source directory missing: {label}")
            for current_root, dirnames, filenames in os.walk(root_dir, followlinks=False):
                dirnames.sort()
                filenames.sort()
                current_path = Path(current_root)
                rel_dir = current_path.relative_to(root_dir)
                for fname in filenames:
                    file_path = current_path / fname
                    if file_path.is_symlink() or not file_path.is_file():
                        continue
                    arcname = (Path("files") / label / rel_dir / fname).as_posix()
                    tar.add(file_path, arcname=arcname, recursive=False)
    return buf.getvalue()


def load_worker_profiles(profiles_file: Path) -> list[LocalProfile]:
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
        source = ExportSource(
            source_id=profile.source_id,
            service=item["plugin_name"],
            version=str(item["version"]),
        )
        if "mysql" in item:
            mysql_cfg = item["mysql"]
            if not isinstance(mysql_cfg, dict):
                raise ValueError("mysql profile block must be an object")
            raw_dirs = item.get("directories") or {}
            if not isinstance(raw_dirs, dict):
                raise ValueError("directories profile block must be an object")
            directories = {str(k): Path(str(v)).resolve() for k, v in raw_dirs.items()}
            loaded.append(
                LocalExportProfile(
                    profile=profile,
                    source=source,
                    export_bytes=lambda m=mysql_cfg, d=directories: _export_mysql_and_dirs(m, d),  # type: ignore[misc]
                    check=lambda m=mysql_cfg, d=directories: _check_mysql_and_dirs(m, d),  # type: ignore[misc]
                    barrier_dir=barrier_dir,
                )
            )
            continue

        export_path = Path(item["export_path"]).resolve()
        loaded.append(
            LocalExportProfile(
                profile=profile,
                source=source,
                export_bytes=lambda p=export_path: p.read_bytes(),  # type: ignore[misc]
                check=lambda p=export_path: p.is_file(),  # type: ignore[misc]
                barrier_dir=barrier_dir,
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
        profiles = load_worker_profiles(args.profiles_file)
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
