"""Trusted worker boundary. No SSH server or host access in these tests."""

import io
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.db import Base
from app.models import Job, Run, Tag, Target, TargetRun, TargetTag
from app.primary.exporter import Source, send_export
from app.primary.pull import Endpoint, Pull
from app.primary.reader import read_export
from tests.test_primary import Memory, pilot

PAYLOAD = b"synthetic inventory\x00" * 600


def make_pull(root, store, source, endpoint):
    engine = create_engine(f"sqlite:///{root}/catalog.db")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        tag = Tag(display_name="remote")
        job = Job(tag=tag, name="Central pull", schedule_cron="0 1 * * *")
        target = Target(name=source.service, plugin_name=source.service)
        db.add_all([job, TargetTag(target=target, tag=tag, origin="DIRECT")])
        db.commit()
        marker = uuid4()
        scratch = root / "scratch"
        scratch.mkdir(mode=0o700)
        (scratch / ".hb-scratch-id").write_text(str(marker))
        return Pull(engine, job.id, target.id, store, scratch, marker, source, endpoint)


@pytest.fixture
def pull(tmp_path, monkeypatch):
    source = Source(service="calcom", version="fixture-18.7", source_id=uuid4())
    replies = []

    def receive(self, capture):
        output = io.BytesIO()
        send_export(source, str(capture), lambda: PAYLOAD, output, control=None)
        replies.append(output.getvalue())
        return replies[-1]

    monkeypatch.setattr(Endpoint, "receive", receive)
    endpoint = Endpoint(
        port=22, user="fixture", identity=tmp_path / "key", hosts=tmp_path / "known"
    )
    (tmp_path / "central").mkdir()
    return make_pull(tmp_path / "central", Memory(), source, endpoint), replies


@pytest.mark.parametrize(
    "fault",
    ["cut", "tail", "missing", "swap", "replay", "version", "clock", "size", "digest", "corrupt"],
)
def test_incomplete_or_wrong_stream_never_publishes(pull, monkeypatch, fault):
    worker, _ = pull
    receive = Endpoint.receive

    def alter(endpoint, capture):
        response = receive(endpoint, capture)
        header, payload = response.split(b"\n", 1)
        data = json.loads(header)
        if fault == "missing":
            return payload
        if fault == "cut":
            return response[:-1]
        if fault == "tail":
            return response + b"x"
        if fault == "corrupt":
            return response[:-1] + b"x"
        if fault == "swap":
            data["source"]["source_id"] = str(uuid4())
        if fault == "replay":
            data["capture_id"] = str(uuid4())
        if fault == "version":
            data["source"]["version"] = "wrong-release"
        if fault == "clock":
            data["cut_time"] = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        if fault == "size":
            data["size_bytes"] = 2**32
        if fault == "digest":
            data["sha256"] = "0" * 64
        return json.dumps(data, sort_keys=True, separators=(",", ":")).encode() + b"\n" + payload

    monkeypatch.setattr(Endpoint, "receive", alter)
    assert worker.tick() is None
    with Session(worker.engine) as db:
        assert db.query(Run).one().status == db.query(TargetRun).one().status == "failed"
    assert not worker.store.points
    assert [p.name for p in worker.scratch.iterdir()] == [".hb-scratch-id"]


def test_no_export_for_changed_binding_or_wrong_destination(pull):
    worker, replies = pull
    worker.store.mounted = "0" * 64
    assert worker.tick() is None
    worker.store.mounted = worker.store.repository_id
    with Session(worker.engine) as db:
        job = db.get(Job, worker.job_id)
        db.add(TargetTag(target=Target(name="Unexpected"), tag=job.tag, origin="DIRECT"))
        db.commit()
    assert worker.tick() is None
    assert not replies


@pytest.mark.parametrize("fault", ["before", "after", "partial", "duplicate", "swapped"])
def test_reconcile_before_another_export(pull, fault):
    worker, replies = pull
    store = worker.store
    store.failure = "before" if fault == "before" else "after"
    assert worker.tick() is None
    store.failure = None
    if fault == "partial":
        del next(iter(store.points.values()))["data/export"]
    if fault == "duplicate":
        store.points["a" * 64] = next(iter(store.points.values()))
    if fault == "swapped":
        worker = replace(worker, source=worker.source.model_copy(update={"source_id": uuid4()}))
    recovered = replace(worker).tick()
    assert len(replies) == (2 if fault == "before" else 1)
    with Session(worker.engine) as db:
        if fault in ("partial", "duplicate", "swapped"):
            assert recovered is None
            assert not db.query(TargetRun).filter_by(status="success").count()
            return
        sid, manifest = recovered
        assert store.snapshots() == [sid]
        assert db.query(TargetRun).filter_by(status="success").one().sha256 == manifest.digest
    assert read_export(store, worker.source, sid, manifest.digest) == PAYLOAD
    with pytest.raises(ValueError):
        read_export(store, worker.source, sid, "0" * 64)
    store.points[sid]["data/export.meta.json"] = b"{}"
    with pytest.raises(ValueError):
        read_export(store, worker.source, sid, manifest.digest)


def test_mixed_billing_and_remote_history(pull, pilot):
    worker, _ = pull
    pilot.store = worker.store
    worker.tick()
    pilot.store.failure = "after"
    assert pilot.tick()["results"][0]["status"] == "failed"
    pilot.store.failure = None
    assert pilot.tick()["results"][0]["status"] == "success"
    assert pilot.source.count == 1
    worker.store.failure = "after"
    assert worker.tick() is None
    worker.store.failure = None
    assert worker.tick() and len(worker.store.snapshots()) == 3


def test_source_rejects_command_before_export(pull):
    worker, replies = pull
    with pytest.raises(ValueError):
        send_export(
            worker.source,
            "other-command",
            lambda: replies.append("called"),
            io.BytesIO(),
            control=None,
        )
    assert not replies


def test_restart_preserves_finished_children(pull):
    worker, _ = pull
    with Session(worker.engine) as db:
        run = Run(job_id=worker.job_id, status="running")
        db.add(TargetRun(run=run, target_id=worker.target_id, status="success"))
        db.commit()
        run_id = run.id
    assert worker.tick()
    with Session(worker.engine) as db:
        interrupted = db.get(Run, run_id)
        assert interrupted.status == "failed"
        assert interrupted.target_runs[0].status == "success"
