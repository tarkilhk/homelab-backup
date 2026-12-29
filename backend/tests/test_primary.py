"""The pilot runs the actual tag scheduler against disposable SQLite and source data."""

import hashlib
import json
from contextlib import contextmanager
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api.metrics import metrics
from app.core.db import Base
from app.models import Job, Run, Tag, Target, TargetRun, TargetTag
from app.primary.billing import files
from app.primary.reader import restore
from app.primary.worker import BillingPilot
from app.services import storage


class Memory:
    repository_id = "1" * 64
    mounted = repository_id

    def check_identity(self):
        if self.repository_id != self.mounted:
            raise RuntimeError()

    def __init__(self):
        self.points = {}
        self.listings = self.reads = 0
        self.failure = None

    def snapshots(self):
        self.listings += 1
        return list(self.points)

    def commit(self, root, *, lease_fd):
        if self.failure == "before":
            raise TimeoutError("secret")
        payload = {
            p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()
        }
        sid = hashlib.sha256(payload["manifest.json"]).hexdigest()
        self.points[sid] = payload
        if self.failure == "after":
            raise TimeoutError("secret")
        if self.failure == "partial":
            del payload["data/database.sql"]
        return sid

    def read(self, sid, member, limit):
        self.reads += 1
        return self.points[sid][member]


class Source:
    def __init__(self, root):
        self.private = root / "private"
        self.public = root / "public"
        self.private.mkdir()
        self.public.mkdir()
        self.count = 0
        self.online = True

    @contextmanager
    def drain(self):
        self.online = False
        self.count += 1
        try:
            yield
        finally:
            self.online = True

    def check(self):
        return self.online

    def dump(self):
        assert not self.online
        return b"-- MySQL dump 10.13\nCREATE TABLE `clients` (id int);\nCREATE TABLE `documents` (id int);\nCREATE TABLE `invoices` (id int);\n-- Dump completed on 2026-01-01 00:00:00\n"

    def files(self):
        return self.private, self.public


def setup(root, store, source, key):
    engine = create_engine(f"sqlite:///{root}/catalog.db")
    Base.metadata.create_all(engine)
    marker = uuid4()
    scratch = root / "scratch"
    scratch.mkdir(mode=0o700)
    (scratch / ".hb-scratch-id").write_text(str(marker))
    with Session(engine) as db:
        tag = Tag(display_name="Pilot")
        target = Target(name="Billing", plugin_name="invoiceninja_composite")
        job = Job(name="Invoice pilot", tag=tag, schedule_cron="*/15 * * * *")
        db.add_all([job, TargetTag(target=target, tag=tag, origin="DIRECT")])
        db.commit()
        return BillingPilot(engine, job.id, target.id, store, source, key, scratch, marker)


@pytest.fixture
def pilot(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "STATE_DIR", tmp_path)
    return setup(tmp_path, Memory(), Source(tmp_path), b"synthetic")


def test_scheduler_verifies_only_new_cut_and_offline_restore(pilot, tmp_path):
    from app.primary.worker import heartbeat

    heartbeat(tmp_path)
    for n in range(3):
        (pilot.source.private / "doc").write_bytes(bytes([n]))
        assert pilot.tick()["results"][0]["status"] == "success"
    assert pilot.store.listings == 0
    assert pilot.store.reads == 3 * 9
    with Session(pilot.engine) as db:
        rows = db.query(TargetRun).order_by(TargetRun.id).all()
        assert len(rows) == 3 and db.query(Run).filter_by(status="success").count() == 3
        assert all(row.artifact_path is None and row.expired_at is None for row in rows)
        gauges = dict(
            line.split()
            for line in metrics(db).splitlines()
            if line.startswith(
                (
                    "homelab_backup_scheduler_heartbeat_timestamp_seconds ",
                    "homelab_backup_billing_verified_cut_timestamp_seconds ",
                )
            )
        )
        assert len(gauges) == 2 and all(float(value) > 0 for value in gauges.values())
        refs = [(json.loads(row.source_identity_json)["snapshot_id"], row.sha256) for row in rows]
    pilot.engine.dispose()
    (tmp_path / "catalog.db").unlink()
    for n, (sid, digest) in enumerate(refs):
        dest = tmp_path / str(n)
        restore(pilot.store, sid, digest, pilot.key, dest)
        assert (dest / "assets/private/doc").read_bytes() == bytes([n])
        bits = [
            (dest / "data" / p).read_bytes()
            for p in ("private.bin", "public.bin", "inventory.json")
        ]
        assert files.extract_one(*bits, "private/doc") == bytes([n])
        with pytest.raises(ValueError):
            restore(pilot.store, sid, digest, b"different", tmp_path / "bad")
        assert not (tmp_path / "bad").exists()


@pytest.mark.parametrize("fault", ["before", "after", "partial"])
def test_interrupted_publication_requires_reconciliation(pilot, fault, caplog):
    from dataclasses import replace

    pilot.store.failure = fault
    assert pilot.tick()["results"][0]["status"] == "failed"
    assert pilot.source.online and pilot.source.count == 1
    with Session(pilot.engine) as db:
        assert db.query(TargetRun).one().status == "failed"
    pilot.store.failure = None
    restarted = replace(pilot)
    status = restarted.tick()["results"][0]["status"]
    assert "secret" not in caplog.text
    assert len(pilot.store.points) == 1
    assert status == ("failed" if fault == "partial" else "success")
    assert pilot.source.count == (2 if fault == "before" else 1)


def test_worker_does_not_run_disabled_job(pilot):
    with Session(pilot.engine) as db:
        db.get(Job, pilot.job_id).enabled = False
        db.commit()
    assert not pilot.tick()["started"]
    assert not pilot.store.points


def test_swapped_repository_fails_before_pause(pilot):
    pilot.store.mounted = "9" * 64
    assert pilot.tick()["results"][0]["status"] == "failed"
    assert pilot.source.count == 0 and not pilot.store.points


def test_ambiguous_publication_preserves_failed_attempt(pilot):
    pilot.store.failure = "after"
    assert pilot.tick()["results"][0]["status"] == "failed"
    (sid,) = pilot.store.points
    pilot.store.points["e" * 64] = pilot.store.points[sid]
    assert pilot.tick()["results"][0]["status"] == "failed"
    assert pilot.source.count == 1
    del pilot.store.points["e" * 64]
    assert pilot.tick()["results"][0]["status"] == "success"
    with Session(pilot.engine) as db:
        first, _, reconciled = db.query(TargetRun).order_by(TargetRun.id).all()
        assert first.generation_id == reconciled.generation_id and first.status == "failed"


def test_post_readback_repository_swap_cannot_succeed(pilot, monkeypatch):
    read = pilot.store.read

    def swapped(*args):
        pilot.store.mounted = "2" * 64
        return read(*args)

    monkeypatch.setattr(pilot.store, "read", swapped)
    assert pilot.tick()["results"][0]["status"] == "failed"


def test_reports_without_scheduler_and_restart_reconciles_only_abandoned_job(
    pilot, tmp_path, monkeypatch
):
    from fastapi.testclient import TestClient

    from app.api.metrics import pilot_report
    from app.primary.worker import heartbeat

    token = tmp_path / "token"
    token.write_text("test-bearer")
    monkeypatch.setenv("HB_METRICS_TOKEN_FILE", str(token))
    with Session(pilot.engine) as db:
        interrupted = Run(job_id=pilot.job_id, status="running")
        db.add(TargetRun(run=interrupted, target_id=pilot.target_id, status="running"))
        db.commit()
    reporter = pilot_report()
    assert {r.path for r in reporter.routes} == {"/metrics"}
    with TestClient(reporter) as client:
        assert client.get("/metrics").status_code == 401
        heartbeat(tmp_path)
        response = client.get("/metrics", headers={"Authorization": "Bearer test-bearer"})
        assert response.status_code == 200
        assert "homelab_backup_scheduler_heartbeat_timestamp_seconds" in response.text
    with Session(pilot.engine) as db:
        assert db.query(Run).one().status == "running"
    assert pilot.tick()["results"][0]["status"] == "success"
    with Session(pilot.engine) as db:
        assert db.query(Run).filter_by(status="failed").one().finished_at
        assert db.query(TargetRun).filter_by(status="failed").one().finished_at


def test_publisher_retains_worker_lock_until_process_exit(pilot, monkeypatch):
    import subprocess
    import sys

    from app.primary import restic

    # A new session outlives its parent worker. It must still exclude a replacement.
    children = []
    start_process = subprocess.Popen

    def launch(argv, **kwargs):
        child = start_process(
            [sys.executable, "-c", "import time;time.sleep(60)"],
            pass_fds=kwargs["pass_fds"],
            start_new_session=True,
        )
        children.append(child)
        raise OSError("simulate worker exit")

    def publish(root, *, lease_fd):
        restic._run_subprocess(["unused"], timeout_seconds=1, max_stdout_bytes=1, lease_fd=lease_fd)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(subprocess, "Popen", launch)
            patch.setattr(pilot.store, "commit", publish)
            assert pilot.tick()["results"][0]["status"] == "failed"
        assert len(children) == 1
        with pytest.raises(BlockingIOError):
            pilot.tick()
    finally:
        for child in children:
            child.kill()
            child.wait()
    assert pilot.tick()["results"][0]["status"] == "success"
