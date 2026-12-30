"""Isolated work-service container-restart drills through Plan 026 LocalWorker + HTTPS restic.

Exercises all 7 non-billing work instances (Cal.com, Docker Gitea, NAS Gitea,
Standard Notes, Paperless-ngx, Monica, Speakr) on a fresh disconnected rootless
Docker daemon against verified HTTPS append-only restic storage.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.control.cli import import_receipt_file
from app.control.schemas import ReportedProfile, RestoreReceipt, ServiceCreateRequest
from app.control.server import create_server_app
from app.control.worker import LocalExportProfile, LocalWorker
from app.primary.exporter import Source
from app.primary.reader import read_export
from app.primary.restic import Store
from tests.integration.work_lab import SCOPES, Lab, work_recipe
from tests.rest_server_lab import AppendOnlyRestServer
from tests.restore_lab import DisposableDestination, RestoreService

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_WORK_DRILL") != "1",
    reason="Requires disposable offline work images on a disconnected rootless daemon",
)

_HOST_FOR_SCOPE = {
    "calcom": "dmz",
    "speakr": "dmz",
    "gitea-nas": "nas",
    "gitea-docker": "docker",
    "standard_notes": "docker",
    "paperless": "docker",
    "monica": "docker",
}


def _start_cooperative_writer(barrier_dir: Path) -> tuple[threading.Event, threading.Thread]:
    """Run a local cooperative writer pulse loop for writer_barrier services."""
    barrier_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    writer_file = barrier_dir / "writer"
    writer_file.touch(mode=0o600)
    stop = threading.Event()
    started = threading.Event()

    def _loop() -> None:
        fd = os.open(str(writer_file), os.O_RDWR)
        try:
            while not stop.is_set():
                fcntl.flock(fd, fcntl.LOCK_SH)
                try:
                    os.utime(fd, None)
                    started.set()
                finally:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                time.sleep(0.02)
        finally:
            os.close(fd)

    t = threading.Thread(target=_loop, daemon=True)
    t.start()
    assert started.wait(2.0), "Cooperative barrier writer failed to start"
    return stop, t


@pytest.mark.parametrize("scope", SCOPES)
def test_detached_work_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    service = scope.split("-")[0]
    host = _HOST_FOR_SCOPE[scope]
    recipe = work_recipe(scope)
    key = secrets.token_hex(16)
    service_id = uuid4()
    source_id = uuid4()
    version = hashlib.sha256("\n".join(recipe.PINS).encode()).hexdigest()
    source = Source.model_validate(dict(service=service, source_id=source_id, version=version))
    binary = Path(os.environ["HB_RESTIC_BINARY"])
    password = tmp_path / "key"
    password.touch(mode=0o600)
    password.write_text(secrets.token_hex(32), encoding="ascii")

    # Configure isolated control server auth tokens.
    worker_token = secrets.token_urlsafe(24)
    proxy_file = tmp_path / "proxy.token"
    workers_file = tmp_path / "worker_tokens.json"
    proxy_file.write_text(secrets.token_urlsafe(24), encoding="ascii")
    workers_file.write_text(json.dumps({host: worker_token}), encoding="utf-8")
    monkeypatch.setenv("HB_PROXY_TOKEN_FILE", str(proxy_file))
    monkeypatch.setenv("HB_WORKER_TOKENS_FILE", str(workers_file))
    monkeypatch.setenv("HB_PUBLIC_ORIGIN", "https://control.test")

    # Start verified HTTPS append-only rest-server storage scoped to this host's repository.
    host_pass = secrets.token_hex(16)
    rest_lab = AppendOnlyRestServer(tmp_path / "nas-rest-server", users={host: host_pass})
    rest_lab.start()
    stop_writer: threading.Event | None = None
    writer_thread: threading.Thread | None = None
    try:
        creds = tmp_path / f"{host}.rest.creds"
        creds.touch(mode=0o600)
        creds.write_text(f"{host}:{host_pass}\n", encoding="ascii")
        store = Store.initialize(
            rest_lab.repo_url(host),
            password,
            binary,
            cacert=rest_lab.ca_cert,
            credentials_file=creds,
        )
        repo_dir = rest_lab.local_repo_path(host)
        repository_id = store.repository_id

        db_path = tmp_path / "homelab_backup_control.db"
        app = create_server_app(db_path)
        catalog = app.state.catalog
        catalog.register_expected_worker(host, f"{host.upper()} host")
        client = TestClient(app, base_url="https://control.test")

        barrier_dir: Path | None = None
        if source.method == "writer_barrier":
            barrier_dir = (tmp_path / "barrier").resolve()
            stop_writer, writer_thread = _start_cooperative_writer(barrier_dir)

        def _capture_bytes() -> bytes:
            try:
                with Lab(recipe.PINS) as origin:
                    data: bytes = recipe.capture(origin, scope, key)
                    origin.require_cut()
                    return data
            except Exception as exc:
                import traceback

                frame = traceback.extract_tb(exc.__traceback__)[-3:]
                where = ", ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frame)
                pytest.fail(
                    f"{scope} capture failed at {where} ({type(exc).__name__})", pytrace=False
                )

        profile = LocalExportProfile(
            profile=ReportedProfile(
                profile_id=f"{host}-{scope}",
                service_id=service_id,
                source_id=source_id,
                plugin_name=service,
                display_name=scope,
                tier="work",
                scope_summary=f"Isolated {scope} application capture",
                exclusions_summary="Transient runtime files",
                recovery_note="Recover into matching pinned container stack",
            ),
            source=source,
            export_bytes=_capture_bytes,
            check=lambda: True,
            barrier_dir=barrier_dir,
            barrier_pause_seconds=300.0,
            barrier_ready_seconds=5.0,
        )
        worker = LocalWorker(
            worker_id=host,
            state_dir=tmp_path / "worker-state",
            scratch_dir=tmp_path / "scratch",
            scratch_marker=uuid4(),
            store=store,
            profiles=[profile],
            server_url="https://control.test",
            token=worker_token,
            http_client=client,
        )

        started = time.monotonic()
        worker.sync_once(execute_requests=False)
        catalog.create_service(
            ServiceCreateRequest(
                worker_id=host,
                profile_id=f"{host}-{scope}",
                schedule_cron="0 3 * * *",
                enabled=True,
            )
        )
        worker.sync_once(execute_requests=False)
        res = worker.run_backup(str(service_id), trigger="manual")
        assert res["status"] == "verified", res
        worker.sync_once(execute_requests=False)

        detail = catalog.get_service_detail(str(service_id))
        verified = [a for a in detail.attempts if a.kind == "backup" and a.status == "verified"]
        assert verified, detail.attempts
        latest = verified[0]
        assert latest.snapshot_id and latest.manifest_digest and latest.cut_time
        sid = latest.snapshot_id
        selected_digest = latest.manifest_digest
        cut_time = latest.cut_time

        assert store.snapshots() == [sid]
        if barrier_dir is not None:
            assert not (barrier_dir / "resume-required.prom").exists()

        receipt_catalog_db = tmp_path / "receipt_verify_control.db"
        shutil.copy2(db_path, receipt_catalog_db)
    finally:
        if stop_writer is not None:
            stop_writer.set()
        if writer_thread is not None:
            writer_thread.join(timeout=2.0)
        rest_lab.stop()

    # Verify the on-disk snapshot carries the stable Plan 026 service=<uuid> tag.
    tagged_raw = subprocess.check_output(
        [
            str(binary),
            "-r",
            str(repo_dir),
            "--password-file",
            str(password),
            "--no-lock",
            "snapshots",
            "--json",
            "--tag",
            f"service={service_id}",
        ],
        env={"PATH": os.environ["PATH"]},
    )
    assert [item["id"] for item in json.loads(tagged_raw)] == [sid]

    # Destroy server catalog, worker state, and scratch before detached offline recovery.
    db_path.unlink()
    shutil.rmtree(tmp_path / "worker-state")
    shutil.rmtree(tmp_path / "scratch")

    recovered = time.monotonic()
    detached = Store(repo_dir, password, repository_id, binary)
    with pytest.raises(ValueError):
        read_export(
            detached, source.model_copy(update={"source_id": uuid4()}), sid, selected_digest
        )
    payload = read_export(detached, source, sid, selected_digest)

    with Lab(recipe.PINS) as lab:
        dest = DisposableDestination(
            destination_id=uuid4(),
            plugin_name=service,
            lab_identity_hex=lab.identity.hex,
            scope=scope,
        )
        restore = RestoreService(lab_destination=dest, artifact_root=tmp_path)
        with pytest.raises(PermissionError):
            restore.restore_work(dest.destination_id, Lab(recipe.PINS), scope, key, payload)
        restore.restore_work(dest.destination_id, lab, scope, key, payload)

        # Import the real isolated container-restart receipt into the Plan 026 server catalog.
        receipt = RestoreReceipt(
            receipt_id=uuid4(),
            service_id=service_id,
            source_id=source_id,
            repository_id=repository_id,
            snapshot_id=sid,
            manifest_digest=selected_digest,
            tested_at=datetime.now(timezone.utc),
            readback_ok=True,
            restart_ok=True,
        )
        receipt_file = tmp_path / f"receipt-{scope}.json"
        receipt_file.write_text(receipt.model_dump_json(), encoding="utf-8")
        msg = import_receipt_file(receipt_catalog_db, receipt_file)
        assert sid in msg

    print(
        scope,
        host,
        sid,
        cut_time,
        len(payload),
        round(recovered - started, 2),
        round(time.monotonic() - recovered, 2),
        flush=True,
    )
