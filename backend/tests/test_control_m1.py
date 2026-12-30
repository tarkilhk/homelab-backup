"""Milestone 1 (Plan 026): Service-first server, autonomous worker, local restic, and receipts."""

from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from test_primary import Source

from app.control.catalog import ReceiptMismatchError, ServerCatalog
from app.control.cli import main as cli_main
from app.control.schemas import ReportedProfile, RestoreReceipt, ServiceCreateRequest
from app.control.server import create_server_app, get_catalog
from app.control.worker import LocalBillingProfile, LocalWorker
from app.primary.reader import restore
from app.primary.restic import Store

BILLING_SERVICE_ID = UUID("00000000-0000-4000-8000-000000000012")
BILLING_SOURCE_ID = UUID(int=12)
PUBLIC_ORIGIN = "https://backup.example.test"


class MemoryStore:
    """Fast in-memory Store double that records restic snapshot tags."""

    def __init__(self, repository_id: str | None = None) -> None:
        self.repository_id = repository_id or ("a" * 64)
        self.mounted = self.repository_id
        self.points: dict[str, dict[str, bytes]] = {}
        self.tags_by_snapshot: dict[str, tuple[str, ...]] = {}
        self.failure: str | None = None

    def check_identity(self) -> None:
        if self.repository_id != self.mounted:
            raise RuntimeError("Repository mismatch")

    def snapshots(self) -> list[str]:
        return list(self.points)

    def commit(self, root: Path, *, lease_fd: int, tags: tuple[str, ...] = ()) -> str:
        if self.failure == "before":
            raise TimeoutError("storage timeout")
        payload = {
            p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()
        }
        sid = hashlib.sha256(payload["manifest.json"]).hexdigest()
        self.points[sid] = payload
        self.tags_by_snapshot[sid] = tags
        if self.failure == "after":
            raise TimeoutError("lost reply")
        return sid

    def read(self, snapshot_id: str, member: str, limit: int) -> bytes:
        return self.points[snapshot_id][member]


class MutableClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.current = start or datetime(2026, 6, 1, 1, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **kwargs: int) -> None:
        self.current += timedelta(**kwargs)


def _billing_profile(root: Path, *, service_id: UUID = BILLING_SERVICE_ID) -> LocalBillingProfile:
    root.mkdir(parents=True, exist_ok=True)
    src = Source(root)
    (src.private / "invoice-001.pdf").write_bytes(b"PDF-BILLING-DOC")
    (src.public / "logo.png").write_bytes(b"PNG-LOGO")
    return LocalBillingProfile(
        profile=ReportedProfile(
            profile_id="invoiceninja_billing",
            service_id=service_id,
            source_id=BILLING_SOURCE_ID,
            plugin_name="invoiceninja_composite",
            display_name="Invoice Ninja",
            tier="work",
            scope_summary="Invoices, clients, documents and application files.",
            exclusions_summary="Temporary caches, sessions and ephemeral logs.",
            recovery_note="Recovery also requires the application key and repository password.",
        ),
        source=src,
        app_key=b"synthetic-app-key",
    )


def _browser_headers(
    proxy_token: str,
    *,
    role: str = "operator",
    csrf: str = "csrf-secret",
    include_write: bool = True,
) -> dict[str, str]:
    headers = {
        "X-HB-Proxy-Token": proxy_token,
        "X-HB-User": f"alice-{role}",
        "X-HB-Role": role,
        "X-HB-Expires": str(int(time.time()) + 600),
        "X-HB-Session-CSRF": csrf,
    }
    if include_write:
        headers["Origin"] = PUBLIC_ORIGIN
        headers["X-HB-CSRF"] = csrf
    return headers


@pytest.fixture
def env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    proxy_token = "proxy-secret-token-123"
    metrics_token = "metrics-secret-token-456"
    worker_tokens = {"docker": "worker-docker-token-789", "nas": "worker-nas-token-000"}

    proxy_file = tmp_path / "proxy.token"
    metrics_file = tmp_path / "metrics.token"
    workers_file = tmp_path / "worker_tokens.json"
    proxy_file.write_text(proxy_token, encoding="ascii")
    metrics_file.write_text(metrics_token, encoding="ascii")
    workers_file.write_text(json.dumps(worker_tokens), encoding="utf-8")

    monkeypatch.setenv("HB_PROXY_TOKEN_FILE", str(proxy_file))
    monkeypatch.setenv("HB_METRICS_TOKEN_FILE", str(metrics_file))
    monkeypatch.setenv("HB_WORKER_TOKENS_FILE", str(workers_file))
    monkeypatch.setenv("HB_PUBLIC_ORIGIN", PUBLIC_ORIGIN)

    return {
        "proxy_token": proxy_token,
        "metrics_token": metrics_token,
        "worker_tokens": worker_tokens,
        "workers_file": workers_file,
    }


def _asgi_client(app) -> httpx.Client:
    return TestClient(app, base_url="https://control.test")


def test_auth_isolation_and_viewer_restrictions(tmp_path: Path, env_setup: dict):
    clock = MutableClock()
    app = create_server_app(tmp_path / "server.db", clock=clock)
    client = TestClient(app)
    proxy_token = env_setup["proxy_token"]
    worker_token = env_setup["worker_tokens"]["docker"]
    metrics_token = env_setup["metrics_token"]

    # 1. Worker sync rejects missing, wrong, browser, and metrics credentials.
    sync_body = {
        "catalog_id": None,
        "applied_revision": 0,
        "applied_service_ids": [],
        "heartbeat_at": clock().isoformat(),
        "profiles": [],
        "results": [],
    }
    assert client.post("/api/v1/worker/sync", json=sync_body).status_code == 401
    assert (
        client.post(
            "/api/v1/worker/sync",
            json=sync_body,
            headers={"Authorization": "Bearer wrong-token"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/worker/sync",
            json=sync_body,
            headers={"Authorization": f"Bearer {metrics_token}"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/worker/sync",
            json=sync_body,
            headers=_browser_headers(proxy_token, role="operator"),
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/api/v1/worker/sync",
            headers={"Authorization": f"Bearer {worker_token}"},
        ).status_code
        == 405
    )

    # 2. Worker bearer token is rejected on browser endpoints.
    assert (
        client.get(
            "/api/v1/services",
            headers={"Authorization": f"Bearer {worker_token}"},
        ).status_code
        == 401
    )

    # 3. Valid worker sync reports Invoice Ninja profile.
    profile = _billing_profile(tmp_path / "src")
    worker = LocalWorker(
        worker_id="docker",
        state_dir=tmp_path / "worker_state",
        scratch_dir=tmp_path / "scratch",
        scratch_marker=uuid4(),
        store=MemoryStore(),
        profiles=[profile],
        server_url="https://control.test",
        token=worker_token,
        http_client=_asgi_client(app),
        clock=clock,
    )
    resp = worker.sync_once()
    assert resp is not None and resp.catalog_status == "ok"

    # 4. Viewer can read services and session, but CANNOT create, edit, probe, or trigger backup.
    viewer_read = _browser_headers(proxy_token, role="viewer", include_write=False)
    viewer_write = _browser_headers(proxy_token, role="viewer", include_write=True)
    op_write = _browser_headers(proxy_token, role="operator", include_write=True)

    assert client.get("/api/v1/session", headers=viewer_read).json()["role"] == "viewer"
    overview = client.get("/api/v1/services", headers=viewer_read)
    assert overview.status_code == 200
    assert len(overview.json()["unscheduled_profiles"]) == 1

    create_payload = {
        "worker_id": "docker",
        "profile_id": "invoiceninja_billing",
        "schedule_cron": "0 2 * * *",
        "enabled": True,
        "labels": ["Finance"],
    }
    assert (
        client.post("/api/v1/services", json=create_payload, headers=viewer_write).status_code
        == 403
    )

    # Operator creates service cleanly.
    created = client.post("/api/v1/services", json=create_payload, headers=op_write)
    assert created.status_code == 201
    sid = created.json()["service_id"]
    assert sid == str(BILLING_SERVICE_ID)

    # Viewer denied on edit, probe, and manual backup.
    assert (
        client.patch(
            f"/api/v1/services/{sid}", json={"enabled": False}, headers=viewer_write
        ).status_code
        == 403
    )
    assert client.post(f"/api/v1/services/{sid}/probe", headers=viewer_write).status_code == 403
    assert client.post(f"/api/v1/services/{sid}/backup", headers=viewer_write).status_code == 403

    # Operator with wrong Origin or wrong CSRF is denied (403).
    bad_csrf = dict(op_write, **{"X-HB-CSRF": "wrong"})
    assert client.post(f"/api/v1/services/{sid}/probe", headers=bad_csrf).status_code == 403
    bad_origin = dict(op_write, Origin="https://evil.example")
    assert client.post(f"/api/v1/services/{sid}/probe", headers=bad_origin).status_code == 403

    # Revoking worker token takes effect immediately on next sync.
    env_setup["workers_file"].write_text(json.dumps({}), encoding="utf-8")
    assert worker.sync_once() is None


def test_ownership_unknown_profile_and_offline_rejections(tmp_path: Path, env_setup: dict):
    clock = MutableClock()
    app = create_server_app(tmp_path / "server.db", worker_offline_seconds=60, clock=clock)
    catalog = get_catalog(app)
    catalog.register_expected_worker("docker", "Docker VM")
    catalog.register_expected_worker("nas", "TarkilNAS")

    client = TestClient(app)
    op = _browser_headers(env_setup["proxy_token"], role="operator")

    # Expected hosts that have never reported are flagged.
    overview = client.get("/api/v1/services", headers=op).json()
    assert {w["worker_id"] for w in overview["missing_workers"]} == {"docker", "nas"}

    # Worker docker syncs with Invoice Ninja profile.
    p_docker = _billing_profile(tmp_path / "src_docker")
    w_docker = LocalWorker(
        worker_id="docker",
        state_dir=tmp_path / "w_docker",
        scratch_dir=tmp_path / "sc_docker",
        scratch_marker=uuid4(),
        store=MemoryStore(),
        profiles=[p_docker],
        server_url="https://control.test",
        token=env_setup["worker_tokens"]["docker"],
        http_client=_asgi_client(app),
        clock=clock,
    )
    assert w_docker.sync_once() is not None

    # Unknown profile rejected (422).
    res = client.post(
        "/api/v1/services",
        json={"worker_id": "docker", "profile_id": "unknown_profile", "schedule_cron": "0 2 * * *"},
        headers=op,
    )
    assert res.status_code == 422

    # Bind Invoice Ninja on docker.
    res = client.post(
        "/api/v1/services",
        json={
            "worker_id": "docker",
            "profile_id": "invoiceninja_billing",
            "schedule_cron": "0 2 * * *",
        },
        headers=op,
    )
    assert res.status_code == 201
    sid = res.json()["service_id"]

    # Duplicate binding on same worker/profile rejected (409).
    dup = client.post(
        "/api/v1/services",
        json={
            "worker_id": "docker",
            "profile_id": "invoiceninja_billing",
            "schedule_cron": "0 3 * * *",
        },
        headers=op,
    )
    assert dup.status_code == 409

    # Second worker reporting the SAME service_id cannot claim ownership (409).
    p_nas_dup = _billing_profile(tmp_path / "src_nas", service_id=BILLING_SERVICE_ID)
    w_nas = LocalWorker(
        worker_id="nas",
        state_dir=tmp_path / "w_nas",
        scratch_dir=tmp_path / "sc_nas",
        scratch_marker=uuid4(),
        store=MemoryStore(),
        profiles=[p_nas_dup],
        server_url="https://control.test",
        token=env_setup["worker_tokens"]["nas"],
        http_client=_asgi_client(app),
        clock=clock,
    )
    assert w_nas.sync_once() is not None
    second_owner = client.post(
        "/api/v1/services",
        json={
            "worker_id": "nas",
            "profile_id": "invoiceninja_billing",
            "schedule_cron": "0 4 * * *",
        },
        headers=op,
    )
    assert second_owner.status_code == 409

    # Going offline preserves last known inventory and rejects manual requests (409).
    clock.advance(seconds=120)
    offline_detail = client.get(f"/api/v1/services/{sid}", headers=op).json()["service"]
    assert offline_detail["worker_status"] == "offline"
    assert offline_detail["status_code"] == "worker_offline"
    assert client.post(f"/api/v1/services/{sid}/backup", headers=op).status_code == 409
    assert client.post(f"/api/v1/services/{sid}/probe", headers=op).status_code == 409


def test_server_outage_worker_restart_empty_catalog_and_lost_ack(tmp_path: Path, env_setup: dict):
    clock = MutableClock()
    db_a = tmp_path / "server_a.db"
    app_a = create_server_app(db_a, clock=clock)
    client_a = TestClient(app_a)
    op = _browser_headers(env_setup["proxy_token"], role="operator")

    store = MemoryStore()
    profile = _billing_profile(tmp_path / "src")
    marker = uuid4()
    state_dir = tmp_path / "worker_state"
    scratch_dir = tmp_path / "scratch"

    worker = LocalWorker(
        worker_id="docker",
        state_dir=state_dir,
        scratch_dir=scratch_dir,
        scratch_marker=marker,
        store=store,
        profiles=[profile],
        server_url="https://control.test",
        token=env_setup["worker_tokens"]["docker"],
        http_client=_asgi_client(app_a),
        clock=clock,
    )
    assert worker.sync_once() is not None

    # Create service with schedule and sync to worker.
    created = client_a.post(
        "/api/v1/services",
        json={
            "worker_id": "docker",
            "profile_id": "invoiceninja_billing",
            "schedule_cron": "0 2 * * *",
            "enabled": True,
            "labels": ["Billing"],
        },
        headers=op,
    )
    assert created.status_code == 201
    sid = created.json()["service_id"]
    assert created.json()["sync_pending"] is True

    assert worker.sync_once() is not None
    # Worker now applied the schedule; next sync reports applied_revision so sync_pending clears.
    assert worker.sync_once() is not None
    assert (
        client_a.get(f"/api/v1/services/{sid}", headers=op).json()["service"]["sync_pending"]
        is False
    )

    # Changing a UI label does NOT mark sync pending or touch the worker schedule.
    label_edit = client_a.patch(
        f"/api/v1/services/{sid}",
        json={"labels": ["Finance", "Priority"]},
        headers=op,
    )
    assert label_edit.status_code == 200
    assert label_edit.json()["labels"] == ["Finance", "Priority"]
    assert label_edit.json()["sync_pending"] is False

    # --- STOP THE SERVER & RESTART THE WORKER ---
    def offline_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("server unreachable")

    restarted_worker = LocalWorker(
        worker_id="docker",
        state_dir=state_dir,
        scratch_dir=scratch_dir,
        scratch_marker=marker,
        store=store,
        profiles=[profile],
        server_url="https://control.test",
        token=env_setup["worker_tokens"]["docker"],
        http_client=httpx.Client(transport=httpx.MockTransport(offline_handler)),
        clock=clock,
    )
    assert restarted_worker.sync_once() is None
    assert restarted_worker.local_schedules()[sid]["schedule_cron"] == "0 2 * * *"

    # Scheduled capture still runs autonomously while server is down!
    clock.advance(minutes=10)
    result = restarted_worker.run_scheduled_backup(sid, expected_cron="0 2 * * *")
    assert result["status"] == "verified"
    snap_id = str(result["snapshot_id"])
    assert store.tags_by_snapshot[snap_id] == (f"service={sid}",)

    # Local Prometheus heartbeat textfile records heartbeat + verified cut time.
    prom_text = (state_dir / "worker_heartbeat.prom").read_text(encoding="utf-8")
    assert 'homelab_backup_worker_heartbeat_timestamp_seconds{worker="docker"}' in prom_text
    assert (
        f'homelab_backup_service_verified_cut_timestamp_seconds{{worker="docker",service_id="{sid}"}}'
        in prom_text
    )

    # --- CONNECT AN EMPTY REPLACEMENT CATALOG ---
    app_empty = create_server_app(tmp_path / "server_empty.db", clock=clock)
    restarted_worker._http_client = _asgi_client(app_empty)
    empty_sync = restarted_worker.sync_once()
    assert empty_sync is not None
    assert empty_sync.catalog_status == "mismatch"

    # Local schedule, service UUID, and bound catalog_id survive untouched!
    bound_cat, applied_rev, mismatch = restarted_worker.catalog_state()
    assert bound_cat == get_catalog(app_a).catalog_id()
    assert applied_rev >= 1
    assert mismatch is True
    assert restarted_worker.local_schedules()[sid]["schedule_cron"] == "0 2 * * *"
    assert restarted_worker.local_schedules()[sid]["enabled"] is True

    # --- RECONNECT ORIGINAL CATALOG & SIMULATE LOST ACKNOWLEDGEMENT ---
    real_client_a = _asgi_client(app_a)
    dropped = {"once": False}

    def drop_first_reply(request: httpx.Request) -> httpx.Response:
        # Deliver the POST to the real server app, then drop the HTTP reply once!
        real_resp = real_client_a.post(
            str(request.url.path),
            content=request.content,
            headers=dict(request.headers),
        )
        if not dropped["once"]:
            dropped["once"] = True
            raise httpx.ReadTimeout("simulated lost ack after server commit")
        return real_resp

    restarted_worker._http_client = httpx.Client(transport=httpx.MockTransport(drop_first_reply))
    # First sync commits on server_a but worker never receives the reply.
    assert restarted_worker.sync_once() is None
    # Second sync resends the exact same attempt_id and receives the ACK.
    recovered_sync = restarted_worker.sync_once()
    assert recovered_sync is not None and recovered_sync.catalog_status == "ok"
    assert str(result["attempt_id"]) in recovered_sync.acked_attempt_ids

    # Server MUST count exactly ONE backup result, never duplicated!
    detail = client_a.get(f"/api/v1/services/{sid}", headers=op).json()
    backup_attempts = [a for a in detail["attempts"] if a["kind"] == "backup"]
    assert len(backup_attempts) == 1
    assert backup_attempts[0]["attempt_id"] == result["attempt_id"]
    assert backup_attempts[0]["status"] == "verified"


@pytest.mark.skipif(not os.getenv("HB_RESTIC_BINARY"), reason="Requires pinned local restic")
def test_real_pinned_restic_tags_label_invariance_and_receipt_import(
    tmp_path: Path, env_setup: dict
):
    binary = Path(os.environ["HB_RESTIC_BINARY"])
    pw_file = tmp_path / "repo.pw"
    pw_file.write_text("milestone1-disposable-password\n", encoding="utf-8")
    store = Store.initialize(tmp_path / "repo", pw_file, binary)

    clock = MutableClock()
    db_path = tmp_path / "server.db"
    app = create_server_app(db_path, clock=clock)
    client = TestClient(app)
    op = _browser_headers(env_setup["proxy_token"], role="operator")

    profile = _billing_profile(tmp_path / "src")
    worker = LocalWorker(
        worker_id="docker",
        state_dir=tmp_path / "worker_state",
        scratch_dir=tmp_path / "scratch",
        scratch_marker=uuid4(),
        store=store,
        profiles=[profile],
        server_url="https://control.test",
        token=env_setup["worker_tokens"]["docker"],
        http_client=_asgi_client(app),
        clock=clock,
    )
    assert worker.sync_once() is not None

    created = client.post(
        "/api/v1/services",
        json={
            "worker_id": "docker",
            "profile_id": "invoiceninja_billing",
            "schedule_cron": "0 2 * * *",
            "labels": ["Work-Billing"],
        },
        headers=op,
    )
    assert created.status_code == 201
    sid = created.json()["service_id"]

    # Manual probe + manual backup via server -> worker -> real pinned restic!
    probe_req = client.post(f"/api/v1/services/{sid}/probe", headers=op)
    assert probe_req.status_code == 202
    assert worker.sync_once() is not None

    backup_req = client.post(f"/api/v1/services/{sid}/backup", headers=op)
    assert backup_req.status_code == 202
    assert worker.sync_once() is not None

    detail1 = client.get(f"/api/v1/services/{sid}", headers=op).json()
    first_verified = detail1["service"]["last_verified_attempt"]
    assert first_verified is not None
    snap1 = first_verified["snapshot_id"]
    digest1 = first_verified["manifest_digest"]

    # Verify exact restic tag on the real repository snapshot!
    assert store.snapshot_tags(snap1) == [f"service={sid}"]

    # Offline restore from real restic snapshot succeeds (and wrong key fails).
    extracted = tmp_path / "restored1"
    restore(store, snap1, digest1, profile.app_key, extracted)
    assert (extracted / "assets/private/invoice-001.pdf").read_bytes() == b"PDF-BILLING-DOC"
    with pytest.raises(ValueError):
        restore(store, snap1, digest1, b"wrong-key", tmp_path / "bad_restore")

    # Import trusted drill receipt via CLI — rejects mismatches, accepts exact match.
    bad_receipt = tmp_path / "bad_receipt.json"
    bad_receipt.write_text(
        json.dumps(
            {
                "receipt_id": str(uuid4()),
                "service_id": sid,
                "source_id": str(BILLING_SOURCE_ID),
                "repository_id": store.repository_id,
                "snapshot_id": snap1,
                "manifest_digest": "0" * 64,  # mismatch!
                "tested_at": clock().isoformat(),
                "readback_ok": True,
                "restart_ok": True,
            }
        ),
        encoding="utf-8",
    )
    assert cli_main(["import-receipt", "--db", str(db_path), "--receipt", str(bad_receipt)]) == 2

    good_receipt = tmp_path / "good_receipt.json"
    receipt_id = str(uuid4())
    good_receipt.write_text(
        json.dumps(
            {
                "receipt_id": receipt_id,
                "service_id": sid,
                "source_id": str(BILLING_SOURCE_ID),
                "repository_id": store.repository_id,
                "snapshot_id": snap1,
                "manifest_digest": digest1,
                "tested_at": clock().isoformat(),
                "readback_ok": True,
                "restart_ok": True,
            }
        ),
        encoding="utf-8",
    )
    assert cli_main(["import-receipt", "--db", str(db_path), "--receipt", str(good_receipt)]) == 0

    # Change UI label -> schedule & stable snapshot tag stay completely intact!
    clock.advance(seconds=30)
    patched = client.patch(
        f"/api/v1/services/{sid}",
        json={"labels": ["Accounting", "Quarterly"]},
        headers=op,
    )
    assert patched.status_code == 200
    assert patched.json()["sync_pending"] is False

    # Take a second backup: tag is still `service=<uuid>`, AND older restore-tested copy stays visible!
    assert client.post(f"/api/v1/services/{sid}/backup", headers=op).status_code == 202
    assert worker.sync_once() is not None

    detail2 = client.get(f"/api/v1/services/{sid}", headers=op).json()
    svc2 = detail2["service"]
    snap2 = svc2["last_verified_attempt"]["snapshot_id"]
    assert snap2 != snap1
    assert store.snapshot_tags(snap2) == [f"service={sid}"]
    assert svc2["last_restore_tested_attempt"]["snapshot_id"] == snap1
    assert svc2["latest_verified_is_restore_tested"] is False
