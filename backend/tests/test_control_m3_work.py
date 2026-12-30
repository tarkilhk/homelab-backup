"""Milestone 3 (Plan 026): All 8 work services via LocalWorker + HTTPS storage, DMZ outage, archive & email."""

from __future__ import annotations

import hashlib
import json
import os
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from rest_server_lab import AppendOnlyRestServer
from test_control_m1 import PUBLIC_ORIGIN, MutableClock, _asgi_client, _browser_headers
from test_control_m2 import cooperative_writer

from app.control.cli import import_receipt_file
from app.control.schemas import ReportedProfile
from app.control.server import create_server_app, get_catalog
from app.control.worker import LocalExportProfile, LocalWorker
from app.primary.exporter import Source as ExportSource
from app.primary.reader import read_export
from app.primary.restic import Store

# Deterministic per-instance UUIDs for all 8 work services across Docker, NAS, and DMZ hosts.
WORK_SPECS: list[dict[str, Any]] = [
    # Tier 1: Two Giteas, Vaultwarden, Cal.com, Speakr
    {
        "worker": "docker",
        "profile_id": "gitea_docker",
        "service_id": UUID("00000000-0000-4000-8000-000000001001"),
        "source_id": UUID("00000000-0000-4000-8000-000000002001"),
        "service": "gitea",
        "version": "28.5.0",
        "display_name": "Gitea (Docker)",
        "scope": "Repositories, issues, LFS, releases and container registry.",
        "payload": {
            "instance": "docker",
            "repo": "acme/platform",
            "issue_title": "Private incident #42",
            "lfs_sha256": hashlib.sha256(b"lfs-docker-blob").hexdigest(),
            "registry_digest": "sha256:" + "1" * 64,
        },
    },
    {
        "worker": "nas",
        "profile_id": "gitea_nas",
        "service_id": UUID("00000000-0000-4000-8000-000000001002"),
        "source_id": UUID("00000000-0000-4000-8000-000000002002"),
        "service": "gitea",
        "version": "28.5.0",
        "display_name": "Gitea (NAS)",
        "scope": "NAS Git repositories, packages and offline website bundle.",
        "payload": {
            "instance": "nas",
            "repo": "nas/company-site",
            "offline_page": "<h1>Offline Static Site</h1>",
            "package_digest": "sha256:" + "2" * 64,
        },
    },
    {
        "worker": "nas",
        "profile_id": "vaultwarden_nas",
        "service_id": UUID("00000000-0000-4000-8000-000000001003"),
        "source_id": UUID("00000000-0000-4000-8000-000000002003"),
        "service": "vaultwarden",
        "version": "1.37.5",
        "display_name": "Vaultwarden",
        "scope": "Vault SQLite database, attachments, Sends and RSA keys.",
        "payload": {
            "vault_cipher": "enc:vault-item-1",
            "attachment_sha256": hashlib.sha256(b"vault-attachment").hexdigest(),
            "send_id": "send-001",
        },
    },
    {
        "worker": "dmz",
        "profile_id": "calcom_dmz",
        "service_id": UUID("00000000-0000-4000-8000-000000001004"),
        "source_id": UUID("00000000-0000-4000-8000-000000002004"),
        "service": "calcom",
        "version": "6.2.0",
        "display_name": "Cal.com",
        "scope": "Bookings, event types and encrypted calendar credentials.",
        "payload": {
            "event_type": "30-min Consultation",
            "booking_uid": "bk-2026-009",
            "encrypted_credential": "aes256:inert-cal-cred",
        },
    },
    {
        "worker": "dmz",
        "profile_id": "speakr_dmz",
        "service_id": UUID("00000000-0000-4000-8000-000000001005"),
        "source_id": UUID("00000000-0000-4000-8000-000000002005"),
        "service": "speakr",
        "version": "0.12.17-lite",
        "display_name": "Speakr",
        "scope": "Transcripts, WAV recordings and pending upload chunks.",
        "payload": {
            "transcript": "Quarterly planning notes",
            "wav_sha256": hashlib.sha256(b"RIFF-WAV-AUDIO").hexdigest(),
            "pending_chunk": "chunk-07",
        },
    },
    # Tier 2: Standard Notes, Paperless, Monica
    {
        "worker": "docker",
        "profile_id": "standard_notes_docker",
        "service_id": UUID("00000000-0000-4000-8000-000000001006"),
        "source_id": UUID("00000000-0000-4000-8000-000000002006"),
        "service": "standard_notes",
        "version": "b67de1ce",
        "display_name": "Standard Notes",
        "scope": "Encrypted notes, account parameters and linked file uploads.",
        "payload": {
            "protocol": "004",
            "note_uuid": "note-abc-1",
            "linked_file_sha256": hashlib.sha256(b"linked-sn-file").hexdigest(),
        },
    },
    {
        "worker": "docker",
        "profile_id": "paperless_docker",
        "service_id": UUID("00000000-0000-4000-8000-000000001007"),
        "source_id": UUID("00000000-0000-4000-8000-000000002007"),
        "service": "paperless",
        "version": "3.6.3",
        "display_name": "Paperless-ngx",
        "scope": "Documents, originals, OCR metadata and manifest.",
        "payload": {
            "doc_title": "Tax Assessment 2026",
            "body_marker": "UNIQUEBODYWORD99",
            "original_sha256": hashlib.sha256(b"PDF-ORIGINAL").hexdigest(),
        },
    },
    {
        "worker": "docker",
        "profile_id": "monica_docker",
        "service_id": UUID("00000000-0000-4000-8000-000000001008"),
        "source_id": UUID("00000000-0000-4000-8000-000000002008"),
        "service": "monica",
        "version": "4.1.2",
        "display_name": "Monica",
        "scope": "Contacts, CRM activities and attachments.",
        "payload": {
            "contact": "Jordan Lee",
            "activity_date": "2026-05-20",
            "attachment_sha256": hashlib.sha256(b"monica-attachment").hexdigest(),
        },
    },
]


def _setup_m3_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    proxy_token = "m3-proxy-token"
    worker_tokens = {
        "docker": "m3-docker-tok",
        "nas": "m3-nas-tok",
        "dmz": "m3-dmz-tok",
    }
    proxy_file = tmp_path / "proxy.token"
    workers_file = tmp_path / "workers.json"
    proxy_file.write_text(proxy_token, encoding="ascii")
    workers_file.write_text(json.dumps(worker_tokens), encoding="utf-8")
    monkeypatch.setenv("HB_PROXY_TOKEN_FILE", str(proxy_file))
    monkeypatch.setenv("HB_WORKER_TOKENS_FILE", str(workers_file))
    monkeypatch.setenv("HB_PUBLIC_ORIGIN", PUBLIC_ORIGIN)
    monkeypatch.setenv("HB_RETENTION_POLICY_URL", "https://gitea.example.test/infra/retention")
    monkeypatch.setenv("HB_MONITORING_URL", "https://grafana.example.test/d/backups")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SMTP_FROM", "backups@example.test")
    monkeypatch.setenv("SMTP_TO", "ops@example.test")
    return {"proxy": proxy_token, **worker_tokens}


@pytest.mark.skipif(not os.getenv("HB_RESTIC_BINARY"), reason="Requires pinned local restic")
def test_milestone3_all_eight_work_services_dmz_outage_archive_and_email(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = Path(os.environ["HB_RESTIC_BINARY"])
    tokens = _setup_m3_env(tmp_path, monkeypatch)
    clock = MutableClock()
    sent_emails: list[tuple[str, str]] = []

    rest = AppendOnlyRestServer(
        tmp_path / "storage",
        users={"docker": "d-secret", "nas": "n-secret", "dmz": "z-secret"},
    )
    rest.start()
    try:
        stores: dict[str, Store] = {}
        for host, secret in (("docker", "d-secret"), ("nas", "n-secret"), ("dmz", "z-secret")):
            pw = tmp_path / f"{host}.pw"
            pw.write_text(f"{host}-repo-pass\n", encoding="utf-8")
            creds = tmp_path / f"{host}.creds"
            creds.write_text(f"{host}:{secret}\n", encoding="utf-8")
            stores[host] = Store.initialize(
                rest.repo_url(host),
                pw,
                binary,
                cacert=rest.ca_cert,
                credentials_file=creds,
            )

        db_path = tmp_path / "control.db"
        app = create_server_app(
            db_path,
            clock=clock,
            failure_notifier=lambda subj, body: sent_emails.append((subj, body)),
        )
        catalog = get_catalog(app)
        catalog.register_expected_worker("docker", "Docker VM")
        catalog.register_expected_worker("nas", "TarkilNAS")
        catalog.register_expected_worker("dmz", "DMZ VM")
        client = TestClient(app)
        op = _browser_headers(tokens["proxy"], role="operator")

        with ExitStack() as stack:
            profiles_by_host: dict[str, list[LocalExportProfile]] = {
                "docker": [],
                "nas": [],
                "dmz": [],
            }
            sources_by_sid: dict[str, ExportSource] = {}
            payloads_by_sid: dict[str, bytes] = {}
            barriers_by_sid: dict[str, Path | None] = {}

            for spec in WORK_SPECS:
                src = ExportSource(
                    source_id=spec["source_id"],
                    service=spec["service"],
                    version=spec["version"],
                )
                raw_payload = json.dumps(spec["payload"], sort_keys=True).encode("utf-8")
                barrier_dir = (
                    stack.enter_context(cooperative_writer(tmp_path / f"bar_{spec['profile_id']}"))
                    if src.method == "writer_barrier"
                    else None
                )
                sid_str = str(spec["service_id"])
                sources_by_sid[sid_str] = src
                payloads_by_sid[sid_str] = raw_payload
                barriers_by_sid[sid_str] = barrier_dir
                profiles_by_host[spec["worker"]].append(
                    LocalExportProfile(
                        profile=ReportedProfile(
                            profile_id=spec["profile_id"],
                            service_id=spec["service_id"],
                            source_id=spec["source_id"],
                            plugin_name=spec["service"],
                            display_name=spec["display_name"],
                            tier="work",
                            scope_summary=spec["scope"],
                            exclusions_summary="Caches and transient logs.",
                            recovery_note="Keep service secrets and repository password offline.",
                        ),
                        source=src,
                        export_bytes=lambda b=raw_payload: b,  # type: ignore[misc]
                        check=lambda: True,
                        barrier_dir=barrier_dir,
                    )
                )

            workers: dict[str, LocalWorker] = {}
            for host in ("docker", "nas", "dmz"):
                workers[host] = LocalWorker(
                    worker_id=host,
                    state_dir=tmp_path / f"state_{host}",
                    scratch_dir=tmp_path / f"scratch_{host}",
                    scratch_marker=uuid4(),
                    store=stores[host],
                    profiles=profiles_by_host[host],
                    server_url="https://control.test",
                    token=tokens[host],
                    http_client=_asgi_client(app),
                    clock=clock,
                )
                assert workers[host].sync_once() is not None

            # Schedule all 8 work services.
            for spec in WORK_SPECS:
                res = client.post(
                    "/api/v1/services",
                    json={
                        "worker_id": spec["worker"],
                        "profile_id": spec["profile_id"],
                        "schedule_cron": "0 2 * * *",
                    },
                    headers=op,
                )
                assert res.status_code == 201
            for w in workers.values():
                assert w.sync_once() is not None

            # 1. Capture and verify all 8 work services through their owning worker & HTTPS repo!
            captured: dict[str, tuple[str, str, str]] = {}
            for spec in WORK_SPECS:
                host = spec["worker"]
                sid_str = str(spec["service_id"])
                res = workers[host].run_scheduled_backup(sid_str)
                assert res["status"] == "verified", (spec["profile_id"], res)
                snap_id = str(res["snapshot_id"])
                digest = str(res["manifest_digest"])
                assert set(stores[host].snapshot_tags(snap_id)) == {
                    f"service={sid_str}",
                    spec["profile_id"],
                }
                captured[sid_str] = (host, snap_id, digest)
                # Confirm cooperative writer resumed with zero lingering alarm!
                bdir = barriers_by_sid[sid_str]
                if bdir is not None:
                    assert not (bdir / "resume-required.prom").exists()

            for w in workers.values():
                assert w.sync_once() is not None

            # 2. Prove DMZ worker continues capturing Cal.com + Speakr during a Docker VM outage!
            def docker_offline(_req: httpx.Request) -> httpx.Response:
                raise httpx.ConnectError("Docker VM unavailable")

            workers["dmz"]._http_client = httpx.Client(
                transport=httpx.MockTransport(docker_offline)
            )
            assert workers["dmz"].sync_once() is None
            for dmz_spec in (s for s in WORK_SPECS if s["worker"] == "dmz"):
                sid_str = str(dmz_spec["service_id"])
                dmz_res = workers["dmz"].run_scheduled_backup(sid_str)
                assert dmz_res["status"] == "verified"
                captured[sid_str] = (
                    "dmz",
                    str(dmz_res["snapshot_id"]),
                    str(dmz_res["manifest_digest"]),
                )

            # Reconnect DMZ worker so its offline results sync into Activity!
            workers["dmz"]._http_client = _asgi_client(app)
            assert workers["dmz"].sync_once() is not None

            # 3. Trigger a storage failure on Speakr -> verify failure email sent ONCE (even on replay)!
            rest.available = False
            speakr_sid = str(WORK_SPECS[4]["service_id"])
            fail_res = workers["dmz"].run_scheduled_backup(speakr_sid)
            assert fail_res["status"] == "failed"
            assert fail_res["error_code"] == "storage_refused"
            rest.available = True
            assert workers["dmz"].sync_once() is not None
            assert len(sent_emails) == 1
            assert "Speakr" in sent_emails[0][0]
            assert "Storage refused" in sent_emails[0][1]
            # Replaying the exact same failed attempt report must NOT send a duplicate email!
            replay_sync = client.post(
                "/api/v1/worker/sync",
                headers={"Authorization": f"Bearer {tokens['dmz']}"},
                json={
                    "catalog_id": catalog.catalog_id(),
                    "applied_revision": workers["dmz"].catalog_state()[1],
                    "applied_service_ids": [speakr_sid],
                    "heartbeat_at": clock().isoformat(),
                    "profiles": [
                        p.profile.model_dump(mode="json") for p in profiles_by_host["dmz"]
                    ],
                    "results": [
                        {
                            "attempt_id": str(fail_res["attempt_id"]),
                            "service_id": speakr_sid,
                            "kind": "backup",
                            "trigger": "scheduled",
                            "status": "failed",
                            "started_at": clock().isoformat(),
                            "finished_at": clock().isoformat(),
                            "error_code": "storage_refused",
                        }
                    ],
                },
            )
            assert replay_sync.status_code == 200
            assert len(sent_emails) == 1

            # 4. Protect historical Vaultwarden evidence when archived:
            #    Import drill receipt, archive Vaultwarden, verify it leaves active Services
            #    but retains full verified + restore-tested history in Service Detail & Activity!
            vw_sid = str(WORK_SPECS[2]["service_id"])
            _, vw_snap, vw_digest = captured[vw_sid]
            vw_receipt = tmp_path / "vw_receipt.json"
            vw_receipt.write_text(
                json.dumps(
                    {
                        "receipt_id": str(uuid4()),
                        "service_id": vw_sid,
                        "source_id": str(WORK_SPECS[2]["source_id"]),
                        "repository_id": stores["nas"].repository_id,
                        "snapshot_id": vw_snap,
                        "manifest_digest": vw_digest,
                        "tested_at": clock().isoformat(),
                        "readback_ok": True,
                        "restart_ok": True,
                    }
                ),
                encoding="utf-8",
            )
            import_receipt_file(db_path, vw_receipt)

            arch = client.post(f"/api/v1/services/{vw_sid}/archive", headers=op)
            assert arch.status_code == 200
            assert arch.json()["status_code"] == "archived"

            overview = client.get("/api/v1/services", headers=op).json()
            assert all(s["service_id"] != vw_sid for s in overview["services"])
            assert len(overview["services"]) == 7  # 8 minus archived Vaultwarden

            vw_detail = client.get(f"/api/v1/services/{vw_sid}", headers=op).json()
            assert vw_detail["service"]["archived_at"] is not None
            assert vw_detail["service"]["last_restore_tested_attempt"]["snapshot_id"] == vw_snap

            # Activity API includes archived Vaultwarden by default and supports filtering!
            act_all = client.get("/api/v1/activity", headers=op).json()
            assert any(
                i["service_id"] == vw_sid and i["service_archived"] for i in act_all["items"]
            )
            act_active = client.get("/api/v1/activity?include_archived=false", headers=op).json()
            assert all(i["service_id"] != vw_sid for i in act_active["items"])
            act_failed = client.get("/api/v1/activity?status=failed", headers=op).json()
            assert any(i["service_id"] == speakr_sid for i in act_failed["items"])

            # Settings API reports workers, external retention links, email configured, archived count!
            settings = client.get("/api/v1/settings", headers=op).json()
            assert settings["retention_note"] == "Retention managed by homelab-infra"
            assert settings["retention_policy_url"] == "https://gitea.example.test/infra/retention"
            assert settings["monitoring_url"] == "https://grafana.example.test/d/backups"
            assert settings["email_notifications_configured"] is True
            assert settings["archived_services_count"] == 1
            assert {w["worker_id"] for w in settings["workers"]} == {"docker", "nas", "dmz"}

            # 5. Delete central catalog and verify offline extraction + assertions + wrong-source rejection
            #    for EVERY ONE of the 8 work services!
            db_path.unlink()
            wrong_source = ExportSource(
                source_id=UUID("00000000-0000-4000-8000-000000009999"),
                service="calcom",
                version="6.2.0",
            )
            for sid_str, (host, snap_id, digest) in captured.items():
                extracted = read_export(stores[host], sources_by_sid[sid_str], snap_id, digest)
                assert extracted == payloads_by_sid[sid_str]
                with pytest.raises(ValueError):
                    read_export(stores[host], wrong_source, snap_id, digest)
    finally:
        rest.stop()


def test_milestone3_astra_review_regressions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify every P1/P2 finding fixed from Astra's Milestone 3 review."""
    import sqlite3
    import threading

    from test_control_m1 import MemoryStore

    from app.control.catalog import ServerCatalog

    tokens = _setup_m3_env(tmp_path, monkeypatch)
    clock = MutableClock()

    # 1. ServerCatalog refuses to initialize into an existing unrelated/legacy SQLite database!
    legacy_db = tmp_path / "homelab_backup.db"
    with sqlite3.connect(legacy_db) as conn:
        conn.execute("CREATE TABLE targets (id INTEGER PRIMARY KEY, name TEXT)")
    bad_cat = ServerCatalog(legacy_db)
    with pytest.raises(RuntimeError, match="unrelated database"):
        bad_cat.catalog_id()

    # 2. Display names with path separators / control chars are rejected by schema validation.
    with pytest.raises(ValueError):
        ReportedProfile(
            profile_id="cal_bad",
            service_id=WORK_SPECS[3]["service_id"],
            source_id=WORK_SPECS[3]["source_id"],
            plugin_name="calcom",
            display_name="/etc/passwd leaked",
            scope_summary="Bookings",
        )

    # 3. Queued backup is atomically cancelled on archive; pending archive warns until ACKed;
    #    and removing an archived profile after ACK never stalls future schedule acknowledgements!
    app = create_server_app(tmp_path / "m3_reg.db", clock=clock)
    client = TestClient(app)
    op = _browser_headers(tokens["proxy"], role="operator")
    store = MemoryStore()

    p1 = LocalExportProfile(
        profile=ReportedProfile(
            profile_id="cal_one",
            service_id=WORK_SPECS[3]["service_id"],
            source_id=WORK_SPECS[3]["source_id"],
            plugin_name="calcom",
            display_name="Cal One",
            scope_summary="Bookings 1",
        ),
        source=ExportSource(
            source_id=WORK_SPECS[3]["source_id"], service="calcom", version="6.2.0"
        ),
        export_bytes=lambda: b"CAL1",
        check=lambda: True,
    )
    p2_sid = UUID("00000000-0000-4000-8000-000000009002")
    p2_src = UUID("00000000-0000-4000-8000-000000009102")
    p2 = LocalExportProfile(
        profile=ReportedProfile(
            profile_id="cal_two",
            service_id=p2_sid,
            source_id=p2_src,
            plugin_name="calcom",
            display_name="Cal Two",
            scope_summary="Bookings 2",
        ),
        source=ExportSource(source_id=p2_src, service="calcom", version="6.2.0"),
        export_bytes=lambda: b"CAL2",
        check=lambda: True,
    )
    marker = uuid4()
    w_state = tmp_path / "w_m3"
    w_scratch = tmp_path / "sc_m3"
    worker = LocalWorker(
        worker_id="dmz",
        state_dir=w_state,
        scratch_dir=w_scratch,
        scratch_marker=marker,
        store=store,
        profiles=[p1, p2],
        server_url="https://control.test",
        token=tokens["dmz"],
        http_client=_asgi_client(app),
        clock=clock,
    )
    assert worker.sync_once() is not None
    sid1 = str(WORK_SPECS[3]["service_id"])
    sid2 = str(p2_sid)
    assert (
        client.post(
            "/api/v1/services",
            json={"worker_id": "dmz", "profile_id": "cal_one", "schedule_cron": "0 2 * * *"},
            headers=op,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/v1/services",
            json={"worker_id": "dmz", "profile_id": "cal_two", "schedule_cron": "0 3 * * *"},
            headers=op,
        ).status_code
        == 201
    )
    assert worker.sync_once() is not None
    assert worker.sync_once() is not None

    # Queue manual backup on sid1, THEN archive sid1 before worker syncs!
    assert client.post(f"/api/v1/services/{sid1}/backup", headers=op).status_code == 202
    archived_resp = client.post(f"/api/v1/services/{sid1}/archive", headers=op)
    assert archived_resp.status_code == 200
    assert archived_resp.json()["sync_pending"] is True
    assert archived_resp.json()["status_label"] == "Archive pending — backups may continue"

    # Worker syncs: must NOT execute the cancelled queued backup!
    assert worker.sync_once() is not None
    assert worker.sync_once() is not None
    assert len(store.points) == 0
    assert (
        client.get(f"/api/v1/services/{sid1}", headers=op).json()["service"]["status_label"]
        == "Archived"
    )

    # Restart worker WITHOUT archived profile p1, edit p2 schedule -> revision MUST acknowledge cleanly!
    worker_without_p1 = LocalWorker(
        worker_id="dmz",
        state_dir=w_state,
        scratch_dir=w_scratch,
        scratch_marker=marker,
        store=store,
        profiles=[p2],
        server_url="https://control.test",
        token=tokens["dmz"],
        http_client=_asgi_client(app),
        clock=clock,
    )
    assert (
        client.patch(
            f"/api/v1/services/{sid2}", json={"schedule_cron": "0 5 * * *"}, headers=op
        ).status_code
        == 200
    )
    assert worker_without_p1.sync_once() is not None
    assert worker_without_p1.sync_once() is not None
    assert (
        client.get(f"/api/v1/services/{sid2}", headers=op).json()["service"]["sync_pending"]
        is False
    )

    # 4. Scheduled capture waiting on _scratch_lock rechecks enabled state after acquiring lock!
    with worker_without_p1._scratch_lock:
        result_box: dict[str, object] = {}

        def run_waiting() -> None:
            result_box.update(worker_without_p1.run_scheduled_backup(sid2))

        t = threading.Thread(target=run_waiting)
        t.start()
        # Disable sid2 in local_schedules while run_waiting is blocked on _scratch_lock!
        with worker_without_p1._connect(write=True) as conn:
            conn.execute("UPDATE local_schedules SET enabled = 0 WHERE service_id = ?", (sid2,))
    t.join(timeout=5.0)
    assert result_box.get("started") is False
    assert len(store.points) == 0
