"""Minimal CLI for service-first server mode and trusted local restore-receipt import."""

from __future__ import annotations

import argparse
from pathlib import Path

from .catalog import ReceiptMismatchError, ServerCatalog
from .schemas import RestoreReceipt
from .server import create_server_app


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
