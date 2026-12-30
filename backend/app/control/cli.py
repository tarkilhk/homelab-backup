"""Minimal CLI for service-first server mode, worker mode, and trusted local receipt import."""

from __future__ import annotations

import argparse
import signal
import time
from pathlib import Path
from uuid import UUID

from app.primary.restic import Store

from .catalog import ReceiptMismatchError, ServerCatalog
from .schemas import RestoreReceipt
from .server import create_server_app
from .worker import LocalWorker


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
        repo: Path | str = (
            args.repository if args.repository.startswith("rest:") else Path(args.repository)
        )
        store = Store(
            repo,
            args.password_file,
            args.repository_id,
            args.restic_binary,
            cacert=args.cacert,
            credentials_file=args.storage_credentials_file,
        )
        worker = LocalWorker(
            worker_id=args.worker_id,
            state_dir=args.state_dir,
            scratch_dir=args.scratch_dir,
            scratch_marker=args.scratch_marker,
            store=store,
            profiles=[],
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
