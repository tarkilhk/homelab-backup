"""Run only on a fresh disconnected rootless daemon with the pinned lab kit."""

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
from uuid import UUID

import pytest
from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.db import Base
from app.models import Target, TargetRun
from app.primary.billing import Proof, files, prove_pair
from app.primary.restic import Store
from tests.integration.billing_lab import APP, DB, PINS, Lab, docker, isolated
from tests.integration.billing_records import attachment, seed, verify
from tests.restore_lab import RestoreService
from tests.test_primary import setup


def logo(revision):
    return f'<svg xmlns="http://www.w3.org/2000/svg"><title>Lab {revision}</title></svg>'.encode()


def verify_assets(target, revision):
    verify(target.php, revision)
    assert docker("exec", target.ids[APP], "cat", "/var/www/app/public/logo/lab.svg") == logo(
        revision
    )
    assert target.php("""<?php echo file_get_contents('http://127.0.0.1/logo/lab.svg');""") == logo(
        revision
    )
    assert docker("exec", target.ids[APP], "test", "-d", "/var/www/app/storage/app/required") == b""


def test_reject_any_network_or_image_substitution():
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
def test_both_cuts_in_fresh_labs():
    with TemporaryDirectory(prefix="hb-billing-") as root:
        exercise(Path(root))


def check_lab():
    assert "name=rootless" in json.loads(docker("info", "--format", "{{json .SecurityOptions}}"))
    assert not docker("ps", "-aq").strip()
    reader = os.environ["HB_READER_IMAGE"]
    for image in (*PINS, reader):
        assert docker("image", "inspect", image, "-f", "{{.Id}}").decode().strip() == image


def schedule(pilot, root):
    # Advance only the next fire time. Cron dispatch, DB job selection and cut time are real.
    timer = pilot.scheduler(root)
    done = Event()
    results = []

    def finished(event):
        if event.job_id == "billing":
            results.append(event.retval)
            done.set()

    timer.add_listener(finished, EVENT_JOB_ERROR | EVENT_JOB_EXECUTED)
    timer.start(paused=True)
    try:
        assert set(j.id for j in timer.get_jobs()) == {"billing", "heartbeat"}
        timer.modify_job("billing", next_run_time=datetime.now(timezone.utc))
        timer.resume()
        assert done.wait(360)
    finally:
        timer.shutdown(wait=True)
    assert (root / "scheduler.heartbeat").is_file()
    assert len(results) == 1 and results[0]["results"][0]["status"] == "success"
    with Session(pilot.engine) as db:
        row = db.query(TargetRun).order_by(TargetRun.id.desc()).first()
        assert row.status == "success"
        ref = json.loads(row.source_identity_json)
        return dict(
            repository=ref["repository"],
            snapshot=ref["snapshot_id"],
            cut=ref["cut"],
            digest=row.sha256,
            capture=row.generation_id,
            size=row.artifact_bytes,
        )


def extract_image(root, ref, folder, bad=None):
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
    ]
    for name in ("primary", "password", "application"):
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
            ref["repository"],
            "--snapshot-id",
            ref["snapshot"],
            "--manifest-digest",
            ref["digest"],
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
        assert completed.returncode == 0 and ref["capture"].encode() in completed.stdout


def exercise(tmp_path):
    check_lab()
    for name in ("password", "application", "wrong"):
        path = tmp_path / name
        path.touch(mode=0o600)
        path.write_bytes(b"base64:" + base64.b64encode(secrets.token_bytes(32)))
    keyfile = tmp_path / "application"
    store = Store.initialize(
        tmp_path / "primary", tmp_path / "password", Path(os.environ["HB_RESTIC_BINARY"])
    )
    points = []
    with Lab(tmp_path, keyfile.read_bytes()) as source:
        source.boot()
        origin = source.database_id, tuple(source.ids.values())
        pilot = setup(tmp_path, store, source, keyfile.read_bytes())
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
            point = schedule(pilot, tmp_path)
            print(
                json.dumps(
                    dict(revision=revision, **point, **source.times, duration=monotonic() - started)
                ),
                flush=True,
            )
            points.append(point)
    assert sorted(store.snapshots()) == sorted(p["snapshot"] for p in points)
    pilot.engine.dispose()
    del pilot, source, store
    (tmp_path / "catalog.db").unlink()
    shutil.rmtree(tmp_path / "scratch")
    check_lab()
    for bad in ("password", "application"):
        extract_image(tmp_path, points[-1], tmp_path / ("bad-" + bad), bad)
    proofs = []
    previous = None
    for revision, point in enumerate(points, 1):
        start = monotonic()
        extract_image(tmp_path, point, tmp_path / f"restore-{revision}")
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
            engine = create_engine("sqlite://")
            Base.metadata.create_all(engine)
            with Session(engine) as db:
                binding = Target(
                    name="Disposable billing",
                    plugin_name="invoiceninja_composite",
                    plugin_config_json=json.dumps({"lab": target.identity.hex}),
                )
                db.add(binding)
                db.commit()
                service = RestoreService(db, lab_destination=binding, artifact_root=members.parent)
                service.restore_billing(binding.id, target)
            engine.dispose()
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
            # Distinguish rejecting a missing document from a generally broken reader.
            docker(
                "exec", "-i", target.ids[APP], "sh", "-ec", 'cat > "$1"', "_", path, data=expected
            )
            verify_assets(target, revision)
            proofs.append(Proof(UUID(point["capture"]), target.identity, True, True))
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
    prove_pair(tuple(UUID(p["capture"]) for p in points), tuple(proofs))
    assert not docker("ps", "-aq").strip()


@pytest.mark.parametrize("failure", ["unlock", "resume", "capture"])
def test_intervention_survives_failed_resume(tmp_path, monkeypatch, failure):
    from contextlib import contextmanager

    from tests.integration import billing_mysql

    (tmp_path / "lab").mkdir()
    lab = Lab(tmp_path / "lab", b"key")
    lab.database_id = "db"
    lab.check = lambda: True
    lab.stop = lambda: None
    should_resume = []

    def resume():
        should_resume.append(True)
        if failure == "resume":
            raise RuntimeError("resume")

    lab.resume = resume

    @contextmanager
    def barrier(run):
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


def test_intervention_survives_unlock_and_teardown_failure(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from tests.integration import billing_lab, billing_mysql

    root = tmp_path / "disposable"
    root.mkdir()
    lab = Lab(root, b"temporary")
    lab.ids[DB] = "f" * 64
    lab.stop = lambda: None
    lab.check = lambda: True

    @contextmanager
    def barrier(run):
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
