"""Isolated Invoice Ninja container-restart drill through Plan 026 LocalWorker + HTTPS restic.

Run only on a fresh disconnected rootless Docker daemon with the pinned offline lab kit.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from uuid import UUID, uuid4

import pytest
from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED
from fastapi.testclient import TestClient

from app.control.cli import import_receipt_file
from app.control.schemas import ReportedProfile, RestoreReceipt, ServiceCreateRequest
from app.control.server import create_server_app
from app.control.worker import LocalBillingProfile, LocalWorker
from app.primary.billing import Proof, files, prove_pair
from app.primary.restic import Store
from tests.integration.billing_lab import APP, DB, PINS, Lab, docker, isolated
from tests.integration.billing_records import attachment, seed, verify
from tests.rest_server_lab import AppendOnlyRestServer
from tests.restore_lab import DisposableDestination, RestoreService

_SERVICE_ID = UUID("11111111-1111-4111-8111-111111111111")
_SOURCE_ID = UUID(int=12)


def logo(revision: int) -> bytes:
    return f'<svg xmlns="http://www.w3.org/2000/svg"><title>Lab {revision}</title></svg>'.encode()


def verify_assets(target: Lab, revision: int) -> None:
    verify(target.php, revision)
    assert docker("exec", target.ids[APP], "cat", "/var/www/app/public/logo/lab.svg") == logo(
        revision
    )
    assert target.php("""<?php echo file_get_contents('http://127.0.0.1/logo/lab.svg');""") == logo(
        revision
    )
    assert docker("exec", target.ids[APP], "test", "-d", "/var/www/app/storage/app/required") == b""


def test_reject_any_network_or_image_substitution() -> None:
    for network, image in [("host", DB), ("bridge", DB), ("none", APP)]:
        state = {
            "HostConfig": {"NetworkMode": network, "Privileged": False, "PortBindings": {}},
            "Image": image,
        }
        with pytest.raises(ValueError):
            isolated(state, "db", DB)


@pytest.mark.skipif(
    os.getenv("RUN_BILLING_DRILL") != "1",
    reason="requires verified offline billing kit and disposable Docker daemon",
)
def test_both_cuts_in_fresh_labs(monkeypatch: pytest.MonkeyPatch) -> None:
    with TemporaryDirectory(prefix="hb-billing-p026-") as root:
        exercise(Path(root), monkeypatch)


def check_lab() -> None:
    assert "name=rootless" in json.loads(docker("info", "--format", "{{json .SecurityOptions}}"))
    assert not docker("ps", "-aq").strip()
    reader = os.environ["HB_READER_IMAGE"]
    for image in (*PINS, reader):
        assert docker("image", "inspect", image, "-f", "{{.Id}}").decode().strip() == image


def _schedule_once(worker: LocalWorker, catalog: object, service_id: UUID) -> dict[str, str | int]:
    """Start the real APScheduler, trigger the persisted cron job once, and sync the result."""
    done = Event()
    job_id = f"svc:{service_id}"

    def _on_event(event: object) -> None:
        if getattr(event, "job_id", None) == job_id:
            done.set()

    worker.start_scheduler(sync_interval_seconds=3600.0)
    try:
        assert worker._scheduler is not None
        worker._scheduler.add_listener(_on_event, EVENT_JOB_ERROR | EVENT_JOB_EXECUTED)
        assert worker._scheduler.get_job(job_id) is not None
        worker._scheduler.modify_job(job_id, next_run_time=datetime.now(timezone.utc))
        assert done.wait(360), "Scheduled billing capture timed out"
    finally:
        worker.stop_scheduler()

    assert (worker.state_dir / "worker_heartbeat.prom").is_file()
    worker.sync_once(execute_requests=False)
    detail = catalog.get_service_detail(str(service_id))  # type: ignore[attr-defined]
    verified = [a for a in detail.attempts if a.kind == "backup" and a.status == "verified"]
    assert verified, detail.attempts
    latest = verified[0]
    assert latest.snapshot_id
    assert latest.manifest_digest
    assert latest.capture_id
    assert latest.repository_id
    assert latest.cut_time
    return {
        "attempt_id": latest.attempt_id,
        "repository": latest.repository_id,
        "snapshot": latest.snapshot_id,
        "cut": latest.cut_time,
        "digest": latest.manifest_digest,
        "capture": latest.capture_id,
        "size": int(latest.bytes_total or 0),
    }


def extract_image(
    repo_dir: Path, root: Path, ref: dict[str, str | int], folder: Path, bad: str | None = None
) -> None:
    folder.mkdir(mode=0o700)
    reader = os.environ["HB_READER_IMAGE"]
    args = [
        "docker",
        "--host",
        os.environ["DOCKER_HOST"],
        "run",
        "--rm",
        "--pull",
        "never",
        "--network",
        "none",
        "--read-only",
        "--user",
        "0:0",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,size=128m,mode=1777",
        "--mount",
        f"type=bind,src={repo_dir},dst=/primary,readonly",
    ]
    for name in ("password", "application"):
        path = root / ("wrong" if bad == name else name)
        args.extend(["--mount", f"type=bind,src={path},dst=/{name},readonly"])
    args.extend(
        [
            "--mount",
            f"type=bind,src={folder},dst=/output",
            reader,
            "--repository",
            "/primary",
            "--password-file",
            "/password",
            "--app-key",
            "/application",
            "--repository-id",
            str(ref["repository"]),
            "--snapshot-id",
            str(ref["snapshot"]),
            "--manifest-digest",
            str(ref["digest"]),
            "--output",
            "/output/restored",
        ]
    )
    completed = subprocess.run(
        args, env={"PATH": os.environ["PATH"]}, capture_output=True, timeout=240
    )
    if bad:
        assert completed.returncode == 2 and not list(folder.iterdir())
    else:
        assert completed.returncode == 0 and str(ref["capture"]).encode() in completed.stdout


def exercise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    check_lab()
    binary = Path(os.environ["HB_RESTIC_BINARY"])
    for name in ("password", "application", "wrong"):
        path = tmp_path / name
        path.touch(mode=0o600)
        path.write_bytes(b"base64:" + base64.b64encode(secrets.token_bytes(32)))
    keyfile = tmp_path / "application"
    password_file = tmp_path / "password"

    # Provision server proxy/worker tokens for the isolated control server.
    worker_token = secrets.token_urlsafe(24)
    proxy_file = tmp_path / "proxy.token"
    workers_file = tmp_path / "worker_tokens.json"
    proxy_file.write_text(secrets.token_urlsafe(24), encoding="ascii")
    workers_file.write_text(json.dumps({"docker": worker_token}), encoding="utf-8")
    monkeypatch.setenv("HB_PROXY_TOKEN_FILE", str(proxy_file))
    monkeypatch.setenv("HB_WORKER_TOKENS_FILE", str(workers_file))
    monkeypatch.setenv("HB_PUBLIC_ORIGIN", "https://control.test")

    # Provision verified HTTPS append-only rest-server storage on the NAS fixture.
    docker_pass = secrets.token_hex(16)
    rest_lab = AppendOnlyRestServer(tmp_path / "nas-rest-server", users={"docker": docker_pass})
    rest_lab.start()
    try:
        creds_file = tmp_path / "docker.rest.creds"
        creds_file.touch(mode=0o600)
        creds_file.write_text(f"docker:{docker_pass}\n", encoding="ascii")
        repo_url = rest_lab.repo_url("docker")
        store = Store.initialize(
            repo_url,
            password_file,
            binary,
            cacert=rest_lab.ca_cert,
            credentials_file=creds_file,
        )
        repo_dir = rest_lab.local_repo_path("docker")

        db_path = tmp_path / "homelab_backup_control.db"
        app = create_server_app(db_path)
        catalog = app.state.catalog
        catalog.register_expected_worker("docker", "Docker VM")
        client = TestClient(app, base_url="https://control.test")

        points: list[dict[str, str | int]] = []
        with Lab(tmp_path, keyfile.read_bytes()) as source:
            source.boot()
            origin = source.database_id, tuple(source.ids.values())
            profile = LocalBillingProfile(
                profile=ReportedProfile(
                    profile_id="docker-invoiceninja",
                    service_id=_SERVICE_ID,
                    source_id=_SOURCE_ID,
                    plugin_name="invoiceninja_composite",
                    display_name="Invoice Ninja",
                    tier="work",
                    scope_summary="MySQL database, encrypted documents, and logos",
                    exclusions_summary="Transient PHP sessions and caches",
                    recovery_note="Requires original APP_KEY alongside encrypted snapshot",
                ),
                source=source,  # type: ignore[arg-type]
                app_key=keyfile.read_bytes(),
            )
            worker = LocalWorker(
                worker_id="docker",
                state_dir=tmp_path / "worker-state",
                scratch_dir=tmp_path / "scratch",
                scratch_marker=uuid4(),
                store=store,
                profiles=[profile],
                server_url="https://control.test",
                token=worker_token,
                http_client=client,
            )
            # Register profile with central server and apply schedule directive.
            worker.sync_once(execute_requests=False)
            catalog.create_service(
                ServiceCreateRequest(
                    worker_id="docker",
                    profile_id="docker-invoiceninja",
                    schedule_cron="0 2 * * *",
                    enabled=True,
                )
            )
            worker.sync_once(execute_requests=False)

            for revision in (1, 2):
                seed(source.php, revision)
                docker(
                    "exec",
                    "-i",
                    source.ids[APP],
                    "sh",
                    "-ec",
                    "mkdir -p storage/app/required; cat > public/logo/lab.svg",
                    data=logo(revision),
                )
                verify_assets(source, revision)
                started = monotonic()
                point = _schedule_once(worker, catalog, _SERVICE_ID)
                print(
                    json.dumps(
                        dict(
                            revision=revision,
                            **point,
                            **source.times,
                            duration=monotonic() - started,
                        )
                    ),
                    flush=True,
                )
                points.append(point)
        assert sorted(store.snapshots()) == sorted(str(p["snapshot"]) for p in points)
        # Keep a copy of the catalog for receipt-import verification after detached recovery,
        # while deleting the live catalog and worker scratch before offline extraction.
        receipt_catalog_db = tmp_path / "receipt_verify_control.db"
        shutil.copy2(db_path, receipt_catalog_db)
    finally:
        rest_lab.stop()

    # Verify snapshots on disk carry the stable Plan 026 service=<uuid> tag for restic forget.
    tagged_raw = subprocess.check_output(
        [
            str(binary),
            "-r",
            str(repo_dir),
            "--password-file",
            str(password_file),
            "--no-lock",
            "snapshots",
            "--json",
            "--tag",
            f"service={_SERVICE_ID}",
        ],
        env={"PATH": os.environ["PATH"]},
    )
    tagged_ids = sorted(item["id"] for item in json.loads(tagged_raw))
    assert tagged_ids == sorted(str(p["snapshot"]) for p in points)

    db_path.unlink()
    shutil.rmtree(tmp_path / "scratch")
    shutil.rmtree(tmp_path / "worker-state")
    check_lab()

    for bad in ("password", "application"):
        extract_image(repo_dir, tmp_path, points[-1], tmp_path / ("bad-" + bad), bad)

    proofs: list[Proof] = []
    previous: bytes | None = None
    for revision, point in enumerate(points, 1):
        start = monotonic()
        extract_image(repo_dir, tmp_path, point, tmp_path / f"restore-{revision}")
        members = tmp_path / f"restore-{revision}/restored/data"
        bits = tuple(
            (members / name).read_bytes()
            for name in ("private.bin", "public.bin", "inventory.json")
        )
        candidates = [
            name
            for name, meta in json.loads(bits[2])["members"].items()
            if meta is not None and name.startswith("private/") and "/documents/" in name
        ]
        assert len(candidates) == 1
        assert files.extract_one(*bits, candidates[0]) == attachment(revision)
        first = monotonic() - start
        expected = attachment(revision)
        dest = members.parent / "assets"
        assert (dest / candidates[0]).read_bytes() == expected
        if previous is not None:
            with pytest.raises(ValueError):
                files.validate(previous, bits[1], bits[2])
        previous = bits[0]
        with Lab(tmp_path, keyfile.read_bytes(), source=origin) as target:
            destination = DisposableDestination(
                destination_id=uuid4(),
                plugin_name="invoiceninja_composite",
                lab_identity_hex=target.identity.hex,
            )
            service = RestoreService(lab_destination=destination, artifact_root=members.parent)
            service.restore_billing(destination.destination_id, target)
            verify_assets(target, revision)
            useful = monotonic() - start
            target.restart()
            verify_assets(target, revision)
            restarted = monotonic() - start
            path = "/var/www/app/storage/app/" + candidates[0].removeprefix("private/")
            if revision == 2:
                docker(
                    "exec",
                    "-i",
                    target.ids[APP],
                    "sh",
                    "-ec",
                    'cat > "$1"',
                    "_",
                    path,
                    data=attachment(1),
                )
                with pytest.raises(ValueError):
                    verify(target.php, revision)
            docker("exec", target.ids[APP], "rm", "--", path)
            with pytest.raises(ValueError):
                verify(target.php, revision)
            docker(
                "exec", "-i", target.ids[APP], "sh", "-ec", 'cat > "$1"', "_", path, data=expected
            )
            verify_assets(target, revision)
            proofs.append(Proof(UUID(str(point["capture"])), target.identity, True, True))

            # Import the real restart-verified receipt into the Plan 026 server catalog via CLI helper.
            receipt = RestoreReceipt(
                receipt_id=uuid4(),
                service_id=_SERVICE_ID,
                source_id=_SOURCE_ID,
                repository_id=str(point["repository"]),
                snapshot_id=str(point["snapshot"]),
                manifest_digest=str(point["digest"]),
                tested_at=datetime.now(timezone.utc),
                readback_ok=True,
                restart_ok=True,
            )
            receipt_file = tmp_path / f"receipt-{revision}.json"
            receipt_file.write_text(receipt.model_dump_json(), encoding="utf-8")
            msg = import_receipt_file(receipt_catalog_db, receipt_file)
            assert str(point["snapshot"]) in msg

            print(
                json.dumps(
                    dict(
                        revision=revision,
                        capture=point["capture"],
                        primary=point["snapshot"],
                        manifest=point["digest"],
                        mixed_document="rejected" if revision == 2 else None,
                        destination=str(target.identity),
                        file=first,
                        useful=useful,
                        restarted=restarted,
                        missing_document="rejected",
                        sha256=hashlib.sha256(expected).hexdigest(),
                    )
                ),
                flush=True,
            )
        shutil.rmtree(dest)
        shutil.rmtree(members.parents[1])
    prove_pair(tuple(UUID(str(p["capture"])) for p in points), tuple(proofs))
    assert not docker("ps", "-aq").strip()


@pytest.mark.parametrize("failure", ["unlock", "resume", "capture"])
def test_intervention_survives_failed_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from contextlib import contextmanager

    from tests.integration import billing_mysql

    (tmp_path / "lab").mkdir()
    lab = Lab(tmp_path / "lab", b"key")
    lab.database_id = "db"
    lab.check = lambda: True  # type: ignore[method-assign]
    lab.stop = lambda: None  # type: ignore[method-assign]
    should_resume: list[bool] = []

    def resume() -> None:
        should_resume.append(True)
        if failure == "resume":
            raise RuntimeError("resume")

    lab.resume = resume  # type: ignore[method-assign]

    @contextmanager
    def barrier(_run: object):
        yield
        if failure == "unlock":
            raise RuntimeError("unlock")

    monkeypatch.setattr(billing_mysql, "barrier", barrier)
    monkeypatch.setattr(billing_mysql, "writable_identity", lambda run: "db", raising=False)
    with pytest.raises(RuntimeError, match=failure):
        with lab.drain():
            (lab.root / "private").mkdir()
            if failure == "capture":
                raise RuntimeError("capture")
    assert bool(should_resume) == (failure != "unlock")
    assert lab.journal.exists() == (failure != "capture")
    assert not (lab.root / "private").exists()


def test_intervention_survives_unlock_and_teardown_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import contextmanager

    from tests.integration import billing_lab, billing_mysql

    root = tmp_path / "disposable"
    root.mkdir()
    lab = Lab(root, b"temporary")
    lab.ids[DB] = "f" * 64
    lab.stop = lambda: None  # type: ignore[method-assign]
    lab.check = lambda: True  # type: ignore[method-assign]

    @contextmanager
    def barrier(_run: object):
        yield
        raise RuntimeError("unlock")

    monkeypatch.setattr(billing_mysql, "barrier", barrier)
    monkeypatch.setattr(billing_lab, "docker", lambda *a, **k: (lab.ids[DB] + "\n").encode())
    with pytest.raises(RuntimeError, match="cleanup"):
        with lab, lab.drain():
            (lab.root / "private").mkdir()
    shutil.rmtree(root)
    assert lab.journal.exists()
    assert lab.journal.parent == tmp_path
    assert lab.journal.read_text() == lab.identity.hex
