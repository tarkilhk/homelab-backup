"""Loopback-only Plan 026 browser fixture (central server + autonomous worker + pinned restic)."""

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
from billing_fixture import Source
from fastapi.testclient import TestClient
from test_control_m1 import BILLING_SERVICE_ID, BILLING_SOURCE_ID, MemoryStore

from app.control.cli import import_receipt_file
from app.control.schemas import ReportedProfile, ServiceCreateRequest, utc_now
from app.control.server import create_server_app, get_catalog
from app.control.worker import LocalBillingProfile, LocalExportProfile, LocalWorker
from app.primary.exporter import Source as ExportSource
from app.primary.reader import restore
from app.primary.restic import Store

ARCHIVED_VW_SERVICE_ID = UUID("00000000-0000-4000-8000-000000001003")
ARCHIVED_VW_SOURCE_ID = UUID("00000000-0000-4000-8000-000000002003")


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
    os.environ["HB_RETENTION_POLICY_URL"] = "https://gitea.example.test/homelab-infra/retention"
    os.environ["HB_MONITORING_URL"] = "https://grafana.example.test/d/homelab-backups"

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

    billing_profile = LocalBillingProfile(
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

    legacy_vw_profile = LocalExportProfile(
        profile=ReportedProfile(
            profile_id="legacy_vaultwarden",
            service_id=ARCHIVED_VW_SERVICE_ID,
            source_id=ARCHIVED_VW_SOURCE_ID,
            plugin_name="calcom",
            display_name="Legacy Vaultwarden 1.37.1",
            tier="work",
            scope_summary="Preserved historical vault and attachment evidence.",
            exclusions_summary="Archived service — no active captures.",
            recovery_note="Historical 1.37.1 recovery record retained read-only.",
        ),
        source=ExportSource(source_id=ARCHIVED_VW_SOURCE_ID, service="calcom", version="1.37.1"),
        export_bytes=lambda: b"LEGACY-VAULTWARDEN-EVIDENCE",
        check=lambda: True,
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
        profiles=[billing_profile, legacy_vw_profile],
        server_url="http://127.0.0.1:18766",
        token=worker_token,
        allow_insecure_loopback=True,
    )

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
    catalog.create_service(
        ServiceCreateRequest(
            worker_id="docker",
            profile_id="legacy_vaultwarden",
            schedule_cron="0 3 * * *",
            enabled=True,
            labels=["Vault"],
        )
    )
    assert worker.sync_once() is not None
    assert worker.sync_once() is not None
    initial = worker.run_backup(str(BILLING_SERVICE_ID), trigger="scheduled")
    assert initial["status"] == "verified", initial
    vw_initial = worker.run_backup(str(ARCHIVED_VW_SERVICE_ID), trigger="scheduled")
    assert vw_initial["status"] == "verified", vw_initial
    assert worker.sync_once() is not None

    # Archive Legacy Vaultwarden so Activity preserves historical evidence cleanly.
    catalog.archive_service(str(ARCHIVED_VW_SERVICE_ID))
    assert worker.sync_once() is not None
    assert worker.sync_once() is not None

    # Extract and verify the initial Invoice Ninja snapshot offline before recording the fixture receipt.
    extracted = root / "verified_restore"
    restore(
        store,  # type: ignore[arg-type]
        str(initial["snapshot_id"]),
        str(initial["manifest_digest"]),
        billing_profile.app_key,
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
