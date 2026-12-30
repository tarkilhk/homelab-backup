"""Loopback-only Milestone 1 browser fixture (real central server + real autonomous worker + restic)."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

import uvicorn
from test_control_m1 import BILLING_SERVICE_ID, BILLING_SOURCE_ID, MemoryStore
from test_primary import Source

from app.control.cli import import_receipt_file
from app.control.schemas import ReportedProfile, ServiceCreateRequest, utc_now
from app.control.server import create_server_app, get_catalog
from app.control.worker import LocalBillingProfile, LocalWorker
from app.primary.reader import restore
from app.primary.restic import Store


def serve(root: Path) -> None:
    restic_bin = os.environ.get("HB_RESTIC_BINARY")
    for key in list(os.environ):
        if key.startswith("HB_"):
            del os.environ[key]

    proxy_token = token_hex(24)
    worker_token = token_hex(24)
    proxy_file = root / "proxy.token"
    workers_file = root / "worker_tokens.json"
    proxy_file.write_text(proxy_token, encoding="ascii")
    workers_file.write_text(json.dumps({"docker": worker_token}), encoding="utf-8")

    os.environ["HB_PROXY_TOKEN_FILE"] = str(proxy_file)
    os.environ["HB_WORKER_TOKENS_FILE"] = str(workers_file)
    os.environ["HB_PUBLIC_ORIGIN"] = "http://127.0.0.1:15174"

    db_path = root / "control.db"
    app = create_server_app(db_path, worker_offline_seconds=90)
    catalog = get_catalog(app)
    catalog.register_expected_worker("docker", "Docker VM")
    catalog.register_expected_worker("nas", "TarkilNAS")

    src_root = root / "billing_src"
    src_root.mkdir(parents=True, exist_ok=True)
    src = Source(src_root)
    (src.private / "invoice-2026-001.pdf").write_bytes(b"PDF-MILESTONE-1")
    (src.public / "logo.png").write_bytes(b"PNG-LOGO-M1")

    profile = LocalBillingProfile(
        profile=ReportedProfile(
            profile_id="invoiceninja_billing",
            service_id=BILLING_SERVICE_ID,
            source_id=BILLING_SOURCE_ID,
            plugin_name="invoiceninja_composite",
            display_name="Invoice Ninja",
            tier="work",
            scope_summary="Invoices, clients, documents and application files.",
            exclusions_summary="Temporary caches, sessions and ephemeral logs.",
            recovery_note="Recovery also requires the original application key and repository password.",
        ),
        source=src,
        app_key=b"synthetic-m1-key",
    )

    if restic_bin and Path(restic_bin).is_file():
        pw_file = root / "repo.pw"
        pw_file.write_text("milestone1-fixture-password\n", encoding="utf-8")
        store: Store | MemoryStore = Store.initialize(root / "repo", pw_file, Path(restic_bin))
    else:
        store = MemoryStore()

    worker = LocalWorker(
        worker_id="docker",
        state_dir=root / "worker_state",
        scratch_dir=root / "scratch",
        scratch_marker=uuid4(),
        store=store,
        profiles=[profile],
        server_url="http://127.0.0.1:18766",
        token=worker_token,
        allow_insecure_loopback=True,
    )

    # Inject verified browser proxy headers on non-worker routes to mirror nginx auth_request.
    async def lab_proxy(scope, receive, send):
        if scope["type"] == "http" and scope["path"] != "/api/v1/worker/sync":
            scope["headers"] = list(scope["headers"]) + [
                (b"x-hb-proxy-token", proxy_token.encode("ascii")),
                (b"x-hb-user", b"tarkil"),
                (b"x-hb-role", b"operator"),
                (b"x-hb-expires", str(int(time.time()) + 3600).encode("ascii")),
                (b"x-hb-session-csrf", b"m1-test-session"),
            ]
        await app(scope, receive, send)

    # Bootstrap initial sync, verified restic backup, and drill receipt BEFORE opening port 18766
    # so the browser fixture starts in a deterministic ready state with zero startup race.
    from fastapi.testclient import TestClient

    bootstrap_client = TestClient(app, base_url="http://127.0.0.1:18766")
    worker._http_client = bootstrap_client
    assert worker.sync_once() is not None
    catalog.create_service(
        ServiceCreateRequest(
            worker_id="docker",
            profile_id="invoiceninja_billing",
            schedule_cron="0 2 * * *",
            enabled=True,
            labels=["Billing"],
        )
    )
    assert worker.sync_once() is not None
    assert worker.sync_once() is not None
    initial = worker.run_backup(str(BILLING_SERVICE_ID), trigger="scheduled")
    assert initial["status"] == "verified", initial
    assert worker.sync_once() is not None

    # Extract and verify the initial snapshot offline before recording the fixture drill receipt.
    # Note: this loopback browser fixture exercises offline extraction without a Docker container restart.
    extracted = root / "verified_restore"
    restore(
        store,  # type: ignore[arg-type]
        str(initial["snapshot_id"]),
        str(initial["manifest_digest"]),
        profile.app_key,
        extracted,
    )
    assert (extracted / "assets/private/invoice-2026-001.pdf").read_bytes() == b"PDF-MILESTONE-1"

    receipt_path = root / "initial_receipt.json"
    receipt_path.write_text(
        json.dumps(
            {
                "receipt_id": str(uuid4()),
                "service_id": str(BILLING_SERVICE_ID),
                "source_id": str(BILLING_SOURCE_ID),
                "repository_id": str(initial["repository_id"]),
                "snapshot_id": str(initial["snapshot_id"]),
                "manifest_digest": str(initial["manifest_digest"]),
                "tested_at": utc_now().isoformat(),
                "readback_ok": True,
                "restart_ok": True,
            }
        ),
        encoding="utf-8",
    )
    import_receipt_file(db_path, receipt_path)

    # Switch worker back to real HTTP client for live outbound sync against uvicorn.
    worker._http_client = None

    config = uvicorn.Config(
        lab_proxy, host="127.0.0.1", port=18766, lifespan="off", access_log=False
    )
    server = uvicorn.Server(config)

    stop_event = threading.Event()

    def run_live_worker() -> None:
        while not server.started and not stop_event.is_set():
            time.sleep(0.05)
        if stop_event.is_set():
            return
        scheduler = worker.start_scheduler(sync_interval_seconds=0.6)
        try:
            while not stop_event.is_set():
                time.sleep(0.2)
        finally:
            scheduler.shutdown(wait=False)

    worker_thread = threading.Thread(target=run_live_worker, daemon=True)
    worker_thread.start()
    try:
        server.run()
    finally:
        stop_event.set()
        worker_thread.join(timeout=5.0)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        serve(Path(directory))
