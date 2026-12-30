"""Milestone 2 (Plan 026): Docker + NAS workers, HTTPS append-only storage, outages, and native restic retention."""

from __future__ import annotations

import base64
import json
import os
import shutil
import ssl
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from rest_server_lab import AppendOnlyRestServer
from test_control_m1 import (
    BILLING_SERVICE_ID,
    BILLING_SOURCE_ID,
    PUBLIC_ORIGIN,
    MutableClock,
    _asgi_client,
    _billing_profile,
    _browser_headers,
)

from app.control.schemas import ReportedProfile
from app.control.server import create_server_app, get_catalog
from app.control.worker import LocalBillingProfile, LocalExportProfile, LocalWorker
from app.primary.exporter import Source as ExportSource
from app.primary.reader import read_export, restore
from app.primary.restic import StorageRefusedError, Store, StoreError

NAS_GITEA_SERVICE_ID = UUID("00000000-0000-4000-8000-000000000101")
NAS_GITEA_SOURCE_ID = UUID("00000000-0000-4000-8000-000000000201")
NAS_VAULT_SERVICE_ID = UUID("00000000-0000-4000-8000-000000000102")
NAS_VAULT_SOURCE_ID = UUID("00000000-0000-4000-8000-000000000202")


@contextmanager
def cooperative_writer(control_dir: Path) -> Iterator[Path]:
    """Run a cooperating local writer that holds shared flock and pulses its heartbeat."""
    control_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(control_dir, 0o700)
    writer_file = control_dir / "writer"
    writer_file.write_bytes(b"alive\n")
    script = (
        "import fcntl, os, sys, time\n"
        "p = sys.argv[1]\n"
        "while True:\n"
        "    fd = os.open(p, os.O_RDWR)\n"
        "    try:\n"
        "        fcntl.flock(fd, fcntl.LOCK_SH)\n"
        "        os.utime(fd)\n"
        "        time.sleep(0.02)\n"
        "        fcntl.flock(fd, fcntl.LOCK_UN)\n"
        "    finally:\n"
        "        os.close(fd)\n"
        "    time.sleep(0.02)\n"
    )
    proc = subprocess.Popen(["python3", "-c", script, str(writer_file)])
    try:
        time.sleep(0.1)
        yield control_dir
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3.0)


def _https_request(
    url: str,
    *,
    method: str,
    user: str,
    password: str,
    ca_cert: Path,
    body: bytes = b"",
) -> int:
    token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    req = Request(url, data=body if method in {"POST", "PUT"} else None, method=method)
    req.add_header("Authorization", f"Basic {token}")
    ctx = ssl.create_default_context(cafile=str(ca_cert))
    try:
        with urlopen(req, context=ctx, timeout=5.0) as resp:
            return int(resp.status)
    except HTTPError as exc:
        return int(exc.code)


def _setup_tokens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    proxy_token = "m2-proxy-token-secret"
    worker_tokens = {"docker": "m2-docker-token", "nas": "m2-nas-token"}
    proxy_file = tmp_path / "proxy.token"
    workers_file = tmp_path / "worker_tokens.json"
    proxy_file.write_text(proxy_token, encoding="ascii")
    workers_file.write_text(json.dumps(worker_tokens), encoding="utf-8")
    monkeypatch.setenv("HB_PROXY_TOKEN_FILE", str(proxy_file))
    monkeypatch.setenv("HB_WORKER_TOKENS_FILE", str(workers_file))
    monkeypatch.setenv("HB_PUBLIC_ORIGIN", PUBLIC_ORIGIN)
    return {"proxy": proxy_token, "docker": worker_tokens["docker"], "nas": worker_tokens["nas"]}


def test_external_worker_alert_rules_with_promtool() -> None:
    promtool = shutil.which("promtool")
    if not promtool:
        candidate = Path("/tmp/hb-promtool-MMa60Qpe/promtool")
        if candidate.is_file():
            promtool = str(candidate)
    if not promtool:
        pytest.skip("promtool not available")
    subprocess.run(
        [promtool, "test", "rules", "workers.test.yml"],
        cwd=Path(__file__).resolve().parents[2] / "deploy" / "monitoring",
        check=True,
    )


@pytest.mark.skipif(not os.getenv("HB_RESTIC_BINARY"), reason="Requires pinned local restic")
def test_milestone2_docker_and_nas_https_append_only_outage_and_retention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = Path(os.environ["HB_RESTIC_BINARY"])
    tokens = _setup_tokens(tmp_path, monkeypatch)
    clock = MutableClock()

    # 1. Start disposable TLS HTTPS append-only rest-server with per-worker accounts and quotas.
    rest = AppendOnlyRestServer(
        tmp_path / "nas_storage",
        users={"docker": "docker-store-secret", "nas": "nas-store-secret"},
        quotas={"docker": 25 * 1024 * 1024, "nas": 25 * 1024 * 1024},
    )
    rest.start()
    try:
        # Reject plaintext rest:http:// or missing CA bundle.
        docker_pw = tmp_path / "docker.pw"
        nas_pw = tmp_path / "nas.pw"
        docker_pw.write_text("docker-repo-password-01\n", encoding="utf-8")
        nas_pw.write_text("nas-repo-password-02\n", encoding="utf-8")

        docker_creds = tmp_path / "docker.creds"
        nas_creds = tmp_path / "nas.creds"
        docker_creds.write_text("docker:docker-store-secret\n", encoding="utf-8")
        nas_creds.write_text("nas:nas-store-secret\n", encoding="utf-8")

        with pytest.raises(StoreError):
            Store.initialize(
                f"rest:http://127.0.0.1:{rest.port}/docker/",
                docker_pw,
                binary,
                cacert=rest.ca_cert,
                credentials_file=docker_creds,
            )
        with pytest.raises(StoreError):
            Store.initialize(
                rest.repo_url("docker"),
                docker_pw,
                binary,
                cacert=None,
                credentials_file=docker_creds,
            )

        # Initialize separate encrypted HTTPS repositories for docker and nas workers.
        docker_store = Store.initialize(
            rest.repo_url("docker"),
            docker_pw,
            binary,
            cacert=rest.ca_cert,
            credentials_file=docker_creds,
        )
        nas_store = Store.initialize(
            rest.repo_url("nas"),
            nas_pw,
            binary,
            cacert=rest.ca_cert,
            credentials_file=nas_creds,
        )
        assert docker_store.repository_id != nas_store.repository_id

        # 2. Prove denied cross-host reads, denied overwrite, and denied deletion on HTTPS storage!
        assert (
            _https_request(
                f"https://127.0.0.1:{rest.port}/nas/config",
                method="GET",
                user="docker",
                password="docker-store-secret",
                ca_cert=rest.ca_cert,
            )
            == 403
        )
        assert (
            _https_request(
                f"https://127.0.0.1:{rest.port}/docker/config",
                method="GET",
                user="nas",
                password="nas-store-secret",
                ca_cert=rest.ca_cert,
            )
            == 403
        )
        assert (
            _https_request(
                f"https://127.0.0.1:{rest.port}/docker/config",
                method="POST",
                user="docker",
                password="docker-store-secret",
                ca_cert=rest.ca_cert,
                body=b"tampered",
            )
            == 403
        )
        assert (
            _https_request(
                f"https://127.0.0.1:{rest.port}/docker/config",
                method="DELETE",
                user="docker",
                password="docker-store-secret",
                ca_cert=rest.ca_cert,
            )
            == 403
        )

        # 3. Boot central server + Docker worker + NAS worker (2 services on NAS for retention test).
        db_path = tmp_path / "control.db"
        app = create_server_app(db_path, worker_offline_seconds=60, clock=clock)
        catalog = get_catalog(app)
        catalog.register_expected_worker("docker", "Docker VM")
        catalog.register_expected_worker("nas", "TarkilNAS")
        client = TestClient(app)
        op = _browser_headers(tokens["proxy"], role="operator")

        docker_profile = _billing_profile(tmp_path / "billing_src")
        docker_worker = LocalWorker(
            worker_id="docker",
            state_dir=tmp_path / "docker_state",
            scratch_dir=tmp_path / "docker_scratch",
            scratch_marker=uuid4(),
            store=docker_store,
            profiles=[docker_profile],
            server_url="https://control.test",
            token=tokens["docker"],
            http_client=_asgi_client(app),
            clock=clock,
        )

        gitea_counter = {"n": 0}
        vault_counter = {"n": 0}
        with (
            cooperative_writer(tmp_path / "barrier_gitea") as gitea_barrier,
            cooperative_writer(tmp_path / "barrier_vault") as vault_barrier,
        ):
            nas_gitea_src = ExportSource(
                source_id=NAS_GITEA_SOURCE_ID, service="gitea", version="28.5.0"
            )
            nas_vault_src = ExportSource(
                source_id=NAS_VAULT_SOURCE_ID, service="vaultwarden", version="1.37.5"
            )

            def export_gitea() -> bytes:
                gitea_counter["n"] += 1
                return f"NAS-GITEA-BUNDLE-V{gitea_counter['n']}".encode("utf-8")

            def export_vault() -> bytes:
                vault_counter["n"] += 1
                return f"NAS-VAULTWARDEN-CUT-V{vault_counter['n']}".encode("utf-8")

            nas_gitea_profile = LocalExportProfile(
                profile=ReportedProfile(
                    profile_id="nas_gitea",
                    service_id=NAS_GITEA_SERVICE_ID,
                    source_id=NAS_GITEA_SOURCE_ID,
                    plugin_name="gitea",
                    display_name="Gitea (NAS)",
                    tier="work",
                    scope_summary="NAS Git repositories, issues, packages and registry.",
                    exclusions_summary="Transient temp directories.",
                    recovery_note="Requires NAS Gitea app secrets and SSH host keys.",
                ),
                source=nas_gitea_src,
                export_bytes=export_gitea,
                check=lambda: True,
                barrier_dir=gitea_barrier,
            )
            nas_vault_profile = LocalExportProfile(
                profile=ReportedProfile(
                    profile_id="nas_vaultwarden",
                    service_id=NAS_VAULT_SERVICE_ID,
                    source_id=NAS_VAULT_SOURCE_ID,
                    plugin_name="vaultwarden",
                    display_name="Vaultwarden (NAS)",
                    tier="work",
                    scope_summary="Vault SQLite DB, attachments, Sends and RSA keys.",
                    exclusions_summary="Reverse-proxy logs.",
                    recovery_note="Requires RSA keys and master password.",
                ),
                source=nas_vault_src,
                export_bytes=export_vault,
                check=lambda: True,
                barrier_dir=vault_barrier,
            )

            nas_worker = LocalWorker(
                worker_id="nas",
                state_dir=tmp_path / "nas_state",
                scratch_dir=tmp_path / "nas_scratch",
                scratch_marker=uuid4(),
                store=nas_store,
                profiles=[nas_gitea_profile, nas_vault_profile],
                server_url="https://control.test",
                token=tokens["nas"],
                http_client=_asgi_client(app),
                clock=clock,
            )

            assert docker_worker.sync_once() is not None
            assert nas_worker.sync_once() is not None

            # Bind services on Docker and NAS.
            for body in (
                {
                    "worker_id": "docker",
                    "profile_id": "invoiceninja_billing",
                    "schedule_cron": "0 2 * * *",
                },
                {
                    "worker_id": "nas",
                    "profile_id": "nas_gitea",
                    "schedule_cron": "0 * * * *",
                },
                {
                    "worker_id": "nas",
                    "profile_id": "nas_vaultwarden",
                    "schedule_cron": "30 * * * *",
                },
            ):
                assert client.post("/api/v1/services", json=body, headers=op).status_code == 201

            assert docker_worker.sync_once() is not None
            assert nas_worker.sync_once() is not None
            assert docker_worker.sync_once() is not None
            assert nas_worker.sync_once() is not None

            # 4. Duplicate manual click rejected (409), first request succeeds through HTTPS rest-server.
            b_sid = str(BILLING_SERVICE_ID)
            assert client.post(f"/api/v1/services/{b_sid}/backup", headers=op).status_code == 202
            assert client.post(f"/api/v1/services/{b_sid}/backup", headers=op).status_code == 409
            assert docker_worker.sync_once() is not None
            docker_detail = client.get(f"/api/v1/services/{b_sid}", headers=op).json()
            docker_snap = docker_detail["service"]["last_verified_attempt"]["snapshot_id"]
            docker_digest = docker_detail["service"]["last_verified_attempt"]["manifest_digest"]
            assert set(docker_store.snapshot_tags(docker_snap)) == {
                f"service={b_sid}",
                "invoiceninja_billing",
            }

            # Prove worker credentials CANNOT delete snapshots directly or via restic forget!
            assert (
                _https_request(
                    f"https://127.0.0.1:{rest.port}/docker/snapshots/{docker_snap}",
                    method="DELETE",
                    user="docker",
                    password="docker-store-secret",
                    ca_cert=rest.ca_cert,
                )
                == 403
            )
            try:
                forget_as_worker = subprocess.run(
                    [
                        str(binary),
                        "--no-cache",
                        "--cacert",
                        str(rest.ca_cert),
                        "-p",
                        str(docker_pw),
                        "forget",
                        docker_snap,
                    ],
                    env={
                        "LC_ALL": "C",
                        "RESTIC_REPOSITORY": f"rest:https://docker:docker-store-secret@127.0.0.1:{rest.port}/docker/",
                    },
                    capture_output=True,
                    timeout=5.0,
                )
                assert forget_as_worker.returncode != 0
            except subprocess.TimeoutExpired:
                pass  # restic retries 403 deletes with backoff; confirm snapshot survived below.
            assert docker_snap in docker_store.snapshots()

            # 5. Stop Docker VM (server unreachable) -> NAS worker captures & verifies independently!
            def offline_server(_req: httpx.Request) -> httpx.Response:
                raise httpx.ConnectError("Docker VM offline")

            nas_worker._http_client = httpx.Client(transport=httpx.MockTransport(offline_server))
            assert nas_worker.sync_once() is None

            # Run 2 captures per NAS service while Docker VM is completely down!
            nas_gitea_snaps: list[tuple[str, str]] = []
            nas_vault_snaps: list[tuple[str, str]] = []
            for _ in range(2):
                clock.advance(seconds=15)
                res_g = nas_worker.run_scheduled_backup(str(NAS_GITEA_SERVICE_ID))
                assert res_g["status"] == "verified"
                nas_gitea_snaps.append((str(res_g["snapshot_id"]), str(res_g["manifest_digest"])))
                clock.advance(seconds=15)
                res_v = nas_worker.run_scheduled_backup(str(NAS_VAULT_SERVICE_ID))
                assert res_v["status"] == "verified"
                nas_vault_snaps.append((str(res_v["snapshot_id"]), str(res_v["manifest_digest"])))

            # Confirm local heartbeat textfile updated on NAS even during Docker VM outage.
            nas_prom = (tmp_path / "nas_state" / "worker_heartbeat.prom").read_text(
                encoding="utf-8"
            )
            assert 'homelab_backup_worker_heartbeat_timestamp_seconds{worker="nas"}' in nas_prom
            assert str(NAS_GITEA_SERVICE_ID) in nas_prom
            assert str(NAS_VAULT_SERVICE_ID) in nas_prom

            # 6. Storage outage + quota enforcement: writers resume cleanly, fail visibly, no false success!
            rest.available = False
            outage_res = nas_worker.run_scheduled_backup(str(NAS_GITEA_SERVICE_ID))
            assert outage_res["status"] == "failed"
            assert outage_res["error_code"] == "storage_refused"
            # Confirm writer barrier alarm was cleared (writers resumed!).
            assert not (gitea_barrier / "resume-required.prom").exists()
            rest.available = True

            # Tight quota (1 byte) -> HTTP 413 Payload Too Large -> storage_refused, writers resumed!
            rest.quotas["nas"] = 1
            assert (
                _https_request(
                    f"https://127.0.0.1:{rest.port}/nas/data/{'0' * 64}",
                    method="POST",
                    user="nas",
                    password="nas-store-secret",
                    ca_cert=rest.ca_cert,
                    body=b"over-quota",
                )
                == 413
            )
            nas_store._timeout_seconds = 5.0
            try:
                quota_res = nas_worker.run_scheduled_backup(str(NAS_GITEA_SERVICE_ID))
            finally:
                nas_store._timeout_seconds = 60.0
            assert quota_res["status"] == "failed"
            assert quota_res["error_code"] == "storage_refused"
            assert not (gitea_barrier / "resume-required.prom").exists()
            rest.quotas["nas"] = 25 * 1024 * 1024

            # Pending disable while NAS was offline: stays pending & enabled on NAS until reconnected!
            pause_resp = client.patch(
                f"/api/v1/services/{NAS_GITEA_SERVICE_ID}",
                json={"enabled": False},
                headers=op,
            )
            assert pause_resp.status_code == 200
            assert pause_resp.json()["sync_pending"] is True
            assert pause_resp.json()["status_label"] == "Pause pending — backups may continue"
            # Still enabled locally on offline NAS!
            assert nas_worker.local_schedules()[str(NAS_GITEA_SERVICE_ID)]["enabled"] is True

            # Reconnect NAS -> acknowledges disable and delivers outage/verified history!
            nas_worker._http_client = _asgi_client(app)
            assert nas_worker.sync_once() is not None
            assert nas_worker.local_schedules()[str(NAS_GITEA_SERVICE_ID)]["enabled"] is False
            assert nas_worker.sync_once() is not None
            paused_after = client.get(
                f"/api/v1/services/{NAS_GITEA_SERVICE_ID}", headers=op
            ).json()["service"]
            assert paused_after["enabled"] is False
            assert paused_after["sync_pending"] is False
            assert paused_after["status_label"] == "Last backup failed"
            assert "Storage refused" in paused_after["status_detail"]
            # Local scheduled runs now skip cleanly after the pause was acknowledged.
            assert nas_worker.run_scheduled_backup(str(NAS_GITEA_SERVICE_ID))["started"] is False

        # 7. Native restic retention (forget --tag service=... --group-by tags + prune) on NAS maintenance!
        nas_local_repo = rest.local_repo_path("nas")
        for svc_id in (NAS_GITEA_SERVICE_ID, NAS_VAULT_SERVICE_ID):
            subprocess.run(
                [
                    str(binary),
                    "--no-cache",
                    "-r",
                    f"local:{nas_local_repo}",
                    "-p",
                    str(nas_pw),
                    "forget",
                    "--tag",
                    f"service={svc_id}",
                    "--group-by",
                    "tags",
                    "--keep-last",
                    "1",
                ],
                check=True,
                capture_output=True,
            )
        subprocess.run(
            [
                str(binary),
                "--no-cache",
                "-r",
                f"local:{nas_local_repo}",
                "-p",
                str(nas_pw),
                "prune",
            ],
            check=True,
            capture_output=True,
        )

        # 8. Delete the server catalog completely and prove offline recovery from BOTH repositories!
        db_path.unlink()

        # Recover Docker Invoice Ninja snapshot without catalog!
        restored_billing = tmp_path / "offline_billing"
        restore(docker_store, docker_snap, docker_digest, docker_profile.app_key, restored_billing)
        assert (
            restored_billing / "assets/private/invoice-001.pdf"
        ).read_bytes() == b"PDF-BILLING-DOC"

        # Recover retained latest snapshot from EACH of the two NAS services after forget + prune!
        remaining_nas_snaps = set(nas_store.snapshots())
        assert len(remaining_nas_snaps) == 2
        latest_gitea_sid, latest_gitea_digest = nas_gitea_snaps[-1]
        latest_vault_sid, latest_vault_digest = nas_vault_snaps[-1]
        assert latest_gitea_sid in remaining_nas_snaps
        assert latest_vault_sid in remaining_nas_snaps
        assert nas_gitea_snaps[0][0] not in remaining_nas_snaps
        assert nas_vault_snaps[0][0] not in remaining_nas_snaps

        gitea_bytes = read_export(nas_store, nas_gitea_src, latest_gitea_sid, latest_gitea_digest)
        vault_bytes = read_export(nas_store, nas_vault_src, latest_vault_sid, latest_vault_digest)
        assert gitea_bytes == b"NAS-GITEA-BUNDLE-V2"
        assert vault_bytes == b"NAS-VAULTWARDEN-CUT-V2"
    finally:
        rest.stop()


def test_milestone2_astra_review_regressions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify every P1/P2 finding fixed from Astra's Milestone 2 review."""
    import concurrent.futures

    from test_control_m1 import MemoryStore

    from app.control.cli import load_worker_profiles
    from app.control.cli import main as cli_main
    from app.control.schemas import ServiceCreateRequest

    tokens = _setup_tokens(tmp_path, monkeypatch)
    clock = MutableClock()
    app = create_server_app(tmp_path / "m2_reg.db", clock=clock)
    client = TestClient(app)
    op = _browser_headers(tokens["proxy"], role="operator")
    store = MemoryStore()

    # 1. Wrong-source export profile is rejected at worker registration.
    bad_export_profile = LocalExportProfile(
        profile=ReportedProfile(
            profile_id="calcom_bad",
            service_id=NAS_GITEA_SERVICE_ID,
            source_id=NAS_GITEA_SOURCE_ID,
            plugin_name="calcom",
            display_name="Cal.com",
            tier="work",
            scope_summary="Bookings",
        ),
        source=ExportSource(
            source_id=NAS_VAULT_SOURCE_ID,  # Mismatched source UUID!
            service="calcom",
            version="6.2.0",
        ),
        export_bytes=lambda: b"dump",
        check=lambda: True,
    )
    with pytest.raises(ValueError, match="binding mismatch"):
        LocalWorker(
            worker_id="nas",
            state_dir=tmp_path / "bad_s",
            scratch_dir=tmp_path / "bad_sc",
            scratch_marker=uuid4(),
            store=store,
            profiles=[bad_export_profile],
            server_url="https://control.test",
            token=tokens["nas"],
        )

    # 2. Concurrent backups for two distinct services serialize cleanly without BlockingIOError.
    svc_a = UUID("00000000-0000-4000-8000-000000000301")
    src_a = UUID("00000000-0000-4000-8000-000000000401")
    svc_b = UUID("00000000-0000-4000-8000-000000000302")
    src_b = UUID("00000000-0000-4000-8000-000000000402")
    p_a = LocalExportProfile(
        profile=ReportedProfile(
            profile_id="cal_a",
            service_id=svc_a,
            source_id=src_a,
            plugin_name="calcom",
            display_name="Cal A",
            scope_summary="Bookings A",
        ),
        source=ExportSource(source_id=src_a, service="calcom", version="6.2.0"),
        export_bytes=lambda: (time.sleep(0.15) or b"CAL-A-DUMP"),
        check=lambda: True,
    )
    p_b = LocalExportProfile(
        profile=ReportedProfile(
            profile_id="cal_b",
            service_id=svc_b,
            source_id=src_b,
            plugin_name="calcom",
            display_name="Cal B",
            scope_summary="Bookings B",
        ),
        source=ExportSource(source_id=src_b, service="calcom", version="6.2.0"),
        export_bytes=lambda: (time.sleep(0.15) or b"CAL-B-DUMP"),
        check=lambda: True,
    )
    marker = uuid4()
    w_state = tmp_path / "w_conc"
    w_scratch = tmp_path / "sc_conc"
    worker = LocalWorker(
        worker_id="nas",
        state_dir=w_state,
        scratch_dir=w_scratch,
        scratch_marker=marker,
        store=store,
        profiles=[p_a, p_b],
        server_url="https://control.test",
        token=tokens["nas"],
        http_client=_asgi_client(app),
        clock=clock,
    )
    assert worker.sync_once() is not None
    for pid in ("cal_a", "cal_b"):
        assert (
            client.post(
                "/api/v1/services",
                json={"worker_id": "nas", "profile_id": pid, "schedule_cron": "0 * * * *"},
                headers=op,
            ).status_code
            == 201
        )
    assert worker.sync_once() is not None

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(worker.run_scheduled_backup, str(svc_a))
        f2 = pool.submit(worker.run_scheduled_backup, str(svc_b))
        assert f1.result()["status"] == "verified"
        assert f2.result()["status"] == "verified"

    # 3. Interrupted running publication reconciles cleanly EVEN after source upgrade,
    #    finalizing the prior running attempt so manual backups are never blocked with 409!
    store.failure = "after"
    interrupted_id = str(uuid4())
    # Simulate a crash right after commit (leaving row in status='running' with capture_id + digest).
    res_fail = worker.run_backup(str(svc_a), trigger="manual", attempt_id=interrupted_id)
    assert res_fail["status"] == "failed"
    with worker._connect(write=True) as conn:
        conn.execute(
            "UPDATE local_attempts SET status = 'running', finished_at = NULL, acked = 0 WHERE attempt_id = ?",
            (interrupted_id,),
        )
    assert worker.sync_once() is not None  # Server sees interrupted_id as running.
    store.failure = None

    # Upgrade source version from 6.2.0 -> 6.3.0 before restarting worker!
    p_a_upgraded = LocalExportProfile(
        profile=p_a.profile,
        source=ExportSource(source_id=src_a, service="calcom", version="6.3.0"),
        export_bytes=lambda: b"CAL-A-V630",
        check=lambda: True,
    )
    restarted = LocalWorker(
        worker_id="nas",
        state_dir=w_state,
        scratch_dir=w_scratch,
        scratch_marker=marker,
        store=store,
        profiles=[p_a_upgraded, p_b],
        server_url="https://control.test",
        token=tokens["nas"],
        http_client=_asgi_client(app),
        clock=clock,
    )
    rec = restarted.run_scheduled_backup(str(svc_a))
    assert rec["status"] == "verified"
    assert restarted.sync_once() is not None
    # Server finalized interrupted_id, so a new manual backup returns 202 (NOT 409)!
    assert client.post(f"/api/v1/services/{svc_a}/backup", headers=op).status_code == 202

    # 4. Worker CLI loads --profiles-file cleanly AND boots even when remote HTTPS storage returns 503!
    export_file = tmp_path / "cal.sql"
    export_file.write_bytes(b"CAL-CLI-DUMP")
    profiles_json = tmp_path / "profiles.json"
    profiles_json.write_text(
        json.dumps(
            [
                {
                    "profile_id": "cal_cli",
                    "service_id": str(svc_a),
                    "source_id": str(src_a),
                    "plugin_name": "calcom",
                    "display_name": "Cal.com CLI",
                    "scope_summary": "Bookings",
                    "version": "6.2.0",
                    "export_path": str(export_file),
                }
            ]
        ),
        encoding="utf-8",
    )
    loaded = load_worker_profiles(profiles_json)
    assert len(loaded) == 1 and loaded[0].profile.profile_id == "cal_cli"

    binary = os.getenv("HB_RESTIC_BINARY")
    if binary:
        rest = AppendOnlyRestServer(tmp_path / "s503", users={"nas": "secret"})
        rest.start()
        try:
            pw = tmp_path / "s503.pw"
            pw.write_text("pw\n", encoding="utf-8")
            creds = tmp_path / "s503.creds"
            creds.write_text("nas:secret\n", encoding="utf-8")
            init_store = Store.initialize(
                rest.repo_url("nas"),
                pw,
                Path(binary),
                cacert=rest.ca_cert,
                credentials_file=creds,
            )
            rest.available = False  # Storage is down (503) at worker CLI boot!
            tok_file = tmp_path / "nas.tok"
            tok_file.write_text(tokens["nas"], encoding="ascii")
            rc = cli_main(
                [
                    "worker",
                    "--worker-id",
                    "nas",
                    "--server-url",
                    "https://127.0.0.1:1",
                    "--token-file",
                    str(tok_file),
                    "--state-dir",
                    str(tmp_path / "cli_state"),
                    "--scratch-dir",
                    str(tmp_path / "cli_scratch"),
                    "--scratch-marker",
                    str(uuid4()),
                    "--profiles-file",
                    str(profiles_json),
                    "--repository",
                    rest.repo_url("nas"),
                    "--repository-id",
                    init_store.repository_id,
                    "--password-file",
                    str(pw),
                    "--restic-binary",
                    binary,
                    "--cacert",
                    str(rest.ca_cert),
                    "--storage-credentials-file",
                    str(creds),
                    "--once",
                ]
            )
            assert rc == 0
            assert (tmp_path / "cli_state" / "worker_heartbeat.prom").is_file()
        finally:
            rest.stop()


def test_cli_loads_invoiceninja_composite_pilot_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify homelab-infra's Invoice Ninja pilot profiles.json loads and backs up cleanly."""
    from app.control.cli import load_worker_profiles
    from app.control.schemas import ServiceCreateRequest

    tokens = _setup_tokens(tmp_path, monkeypatch)
    export_file = tmp_path / "invoiceninja.tar"
    export_payload = b"invoiceninja-consistent-bundle-bytes"
    export_file.write_bytes(export_payload)

    service_id = UUID("994c25c3-a5d9-4e82-b92a-b61e5dedab90")
    source_id = UUID("00000000-0000-0000-0000-00000000000c")
    profiles_json = tmp_path / "profiles.json"
    profiles_json.write_text(
        json.dumps(
            [
                {
                    "profile_id": "invoiceninja_billing",
                    "service_id": str(service_id),
                    "source_id": str(source_id),
                    "plugin_name": "invoiceninja_composite",
                    "display_name": "Invoice Ninja",
                    "tier": "work",
                    "version": "5.14.1",
                    "export_path": str(export_file),
                    "scope_summary": "Invoices, clients, documents, MySQL database dump, and files.",
                    "exclusions_summary": "Temporary caches, sessions, and logs.",
                    "recovery_note": "Requires Invoice Ninja APP_KEY and docker restic password.",
                }
            ]
        ),
        encoding="utf-8",
    )

    loaded = load_worker_profiles(profiles_json)
    assert len(loaded) == 1
    assert isinstance(loaded[0], LocalExportProfile)
    assert loaded[0].source.service == "invoiceninja_composite"
    assert loaded[0].source.method == "online_dump"

    binary_env = os.getenv("HB_RESTIC_BINARY")
    if not binary_env:
        return
    binary = Path(binary_env)
    rest = AppendOnlyRestServer(tmp_path / "rest", users={"docker": "pilot-pass"})
    rest.start()
    try:
        pw = tmp_path / "docker.pw"
        pw.write_text("pilot-repo-secret", encoding="ascii")
        os.chmod(pw, 0o600)
        creds = tmp_path / "docker.creds"
        creds.write_text("docker:pilot-pass\n", encoding="ascii")
        os.chmod(creds, 0o600)

        store = Store.initialize(
            rest.repo_url("docker"),
            pw,
            binary,
            cacert=rest.ca_cert,
            credentials_file=creds,
        )
        app = create_server_app(tmp_path / "control.db")
        app.state.catalog.register_expected_worker("docker", "Docker VM")
        client = TestClient(app, base_url=PUBLIC_ORIGIN)

        worker = LocalWorker(
            worker_id="docker",
            state_dir=tmp_path / "state",
            scratch_dir=tmp_path / "scratch",
            scratch_marker=uuid4(),
            store=store,
            profiles=loaded,
            server_url=PUBLIC_ORIGIN,
            token=tokens["docker"],
            http_client=client,
        )
        worker.sync_once(execute_requests=False)
        app.state.catalog.create_service(
            ServiceCreateRequest(
                worker_id="docker",
                profile_id="invoiceninja_billing",
                schedule_cron="0 2 * * *",
                enabled=True,
            )
        )
        worker.sync_once(execute_requests=False)
        result = worker.run_backup(str(service_id), trigger="manual")
        assert result["status"] == "verified", result
        worker.sync_once(execute_requests=False)

        detail = app.state.catalog.get_service_detail(str(service_id))
        latest = detail.attempts[0]
        assert latest.status == "verified"
        assert latest.snapshot_id and latest.manifest_digest

        detached = Store(rest.local_repo_path("docker"), pw, store.repository_id, binary)
        restored = read_export(
            detached, loaded[0].source, latest.snapshot_id, latest.manifest_digest
        )
        assert restored == export_payload
    finally:
        rest.stop()


def test_cli_loads_direct_mysql_and_dirs_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify direct mysql + directories profiles run mysqldump and pack read-only files cleanly."""
    import io
    import subprocess
    import tarfile

    from app.control.cli import load_worker_profiles

    env_secret = tmp_path / "invoiceninja.env"
    env_secret.write_text("# comment\nMYSQL_PASSWORD='super-secret-db-pass'\n", encoding="utf-8")
    pub_logo = tmp_path / "public_logo"
    storage_app = tmp_path / "storage_app"
    pub_logo.mkdir()
    storage_app.mkdir()
    (pub_logo / "logo.svg").write_text("<svg/>", encoding="utf-8")
    (storage_app / "invoice.pdf").write_bytes(b"%PDF-1.7-test")

    profiles_json = tmp_path / "profiles.json"
    profiles_json.write_text(
        json.dumps(
            [
                {
                    "profile_id": "invoiceninja_billing",
                    "service_id": "994c25c3-a5d9-4e82-b92a-b61e5dedab90",
                    "source_id": "00000000-0000-0000-0000-00000000000c",
                    "plugin_name": "invoiceninja_composite",
                    "display_name": "Invoice Ninja",
                    "tier": "work",
                    "version": "5.14.1",
                    "mysql": {
                        "host": "invoiceninja-mysql",
                        "port": 3306,
                        "database": "ninja",
                        "user": "ninja",
                        "password_file": str(env_secret),
                        "password_key": "MYSQL_PASSWORD",
                    },
                    "directories": {
                        "public_logo": str(pub_logo),
                        "storage_app": str(storage_app),
                    },
                    "scope_summary": "MySQL dump, documents, and logos.",
                }
            ]
        ),
        encoding="utf-8",
    )

    loaded = load_worker_profiles(profiles_json)
    assert len(loaded) == 1
    prof = loaded[0]
    assert isinstance(prof, LocalExportProfile)

    captured_calls: list[tuple[list[str], str]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        env = kwargs.get("env")
        pwd = env.get("MYSQL_PWD", "") if isinstance(env, dict) else ""
        captured_calls.append((cmd, str(pwd)))
        if cmd[0] == "mysql":
            return subprocess.CompletedProcess(cmd, 0, stdout=b"1\n", stderr=b"")
        out_f = kwargs.get("stdout")
        if hasattr(out_f, "write"):
            out_f.write(b"-- MySQL dump\nCREATE TABLE invoices (id INT);\n")  # type: ignore[union-attr]
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert prof.check() is True
    assert prof.export_to_file is not None
    out_archive = tmp_path / "out.tar.gz"
    prof.export_to_file(out_archive)
    payload = out_archive.read_bytes()
    assert len(captured_calls) == 2
    assert captured_calls[0][1] == "super-secret-db-pass"
    assert "super-secret-db-pass" not in " ".join(captured_calls[0][0])
    assert "super-secret-db-pass" not in " ".join(captured_calls[1][0])

    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tar:
        names = sorted(tar.getnames())
        assert names == [
            "database.sql",
            "files/public_logo/logo.svg",
            "files/storage_app/invoice.pdf",
        ]
        sql_member = tar.extractfile("database.sql")
        assert sql_member is not None and b"CREATE TABLE invoices" in sql_member.read()
