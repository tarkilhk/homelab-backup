"""A policy can expire a verified surplus copy, never the evidence for the floor."""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.core.target_locks import get_target_operation_lock
from app.models import Job, Run, Tag, Target, TargetRun, TargetTag
from app.services import retention

NOW = datetime(2026, 12, 29, 8, 30, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path, monkeypatch, db_session):
    monkeypatch.setattr(retention, "repository_root", lambda: tmp_path)
    db = db_session
    target = Target(
        name="Lab", slug="lab", plugin_name="profilarr", plugin_config_json='{"profile_id":"test"}'
    )
    tag = Tag(display_name="nightly")
    db.add_all([target, tag])
    db.flush()
    job = Job(
        tag_id=tag.id,
        name="daily",
        schedule_cron="0 0 * * *",
        retention_policy_json='{"rules":[{"unit":"day","window":7}]}',
    )
    db.add_all([job, TargetTag(target_id=target.id, tag_id=tag.id, origin="DIRECT")])
    db.commit()

    def add(age, *, owner=job, success=True):
        when = NOW - timedelta(days=age)
        run = Run(
            job_id=owner.id,
            status="success" if success else "failed",
            started_at=when,
            finished_at=when,
        )
        db.add(run)
        db.flush()
        copy = TargetRun(
            run_id=run.id,
            target_id=target.id,
            started_at=when,
            finished_at=when,
            status=run.status,
            generation_id=str(run.id),
            source_identity_json=target.plugin_config_json,
        )
        if success:
            path = tmp_path / target.slug / when.date().isoformat() / f"{run.id}.bin"
            path.parent.mkdir(parents=True, exist_ok=True)
            data = f"data {run.id}".encode()
            path.write_bytes(data)
            copy.artifact_bytes = len(data)
            copy.artifact_path = str(path)
            copy.sha256 = hashlib.sha256(data).hexdigest()
            Path(str(path) + ".meta.json").write_text(
                json.dumps(
                    dict(
                        plugin_name=target.plugin_name,
                        target_slug=target.slug,
                        artifact_path=str(path),
                        artifact_bytes=len(data),
                        sha256=copy.sha256,
                    )
                )
            )
        db.add(copy)
        db.commit()
        return copy

    return retention.RetentionService(db, clock=lambda: NOW), add, job, target


@pytest.mark.parametrize("count", [0, 1, 2, 30])
def test_floor_and_positive_control(store, db_session, count):
    svc, add, job, target = store
    copies = [add(0 if i == 0 else 10 + i) for i in range(count)]
    preview = svc.apply_all(dry_run=True)
    assert preview["delete_count"] == max(count - 2, 0)
    assert preview["keep_count"] == min(count, 2)
    assert all(Path(c.artifact_path).exists() for c in copies)
    result = svc.apply_all(preview_id=preview["preview_id"])
    assert result["delete_count"] == max(count - 2, 0)
    for index, c in enumerate(copies):
        assert Path(c.artifact_path).exists() == (index < 2)
        assert Path(c.artifact_path + ".meta.json").exists() == (index < 2)
        assert bool(c.expired_at) == (index >= 2)
    assert db_session.query(Run).count() == db_session.query(TargetRun).count() == count
    assert svc.apply_all()["delete_count"] == 0
    with pytest.raises(retention.StalePreview):
        svc.apply_all(preview_id=preview["preview_id"])


@pytest.mark.parametrize(
    "issue",
    [
        "failed_month",
        "overdue",
        "truncated",
        "corrupt",
        "missing_sidecar",
        "retry",
        "held",
        "proof",
        "rebind",
        "ambiguous",
        "no_policy",
        "reader",
        "wrong_store",
    ],
)
def test_uncertainty_preserves_old_copy(store, db_session, issue, monkeypatch):
    svc, add, job, target = store
    newest = add(3 if issue == "overdue" else 0)
    other = add(11)
    old = add(40)
    path = Path(newest.artifact_path)
    if issue == "failed_month":
        for age in range(30):
            add(age, success=False)
    if issue == "truncated":
        path.write_bytes(b"x")
    if issue == "corrupt":
        path.write_bytes(b"x" * newest.artifact_bytes)
    if issue == "missing_sidecar":
        Path(str(path) + ".meta.json").unlink()
    if issue == "retry":
        other.generation_id = newest.generation_id
    if issue == "held":
        old.held = True
    if issue == "proof":
        old.proven_at = NOW
    if issue == "rebind":
        target.plugin_config_json = '{"profile_id":"another"}'
    if issue == "ambiguous":
        old.generation_id = None
    if issue == "no_policy":
        job.retention_policy_json = None
    if issue == "wrong_store":
        monkeypatch.setattr(retention, "repository_root", lambda: (_ for _ in ()).throw(OSError()))
    db_session.commit()
    lock = get_target_operation_lock(target.id)
    if issue == "reader":
        lock.acquire()
    try:
        result = svc.apply_for_job_target(job.id, target.id)
        assert result["delete_count"] == 0
        assert Path(old.artifact_path).read_bytes()
        assert not old.expired_at
    finally:
        if issue == "reader":
            lock.release()


def test_shared_jobs_and_stale_decision(store, db_session):
    svc, add, job, target = store
    add(0)
    add(9)
    old = add(22)
    p = svc.preview(job.id, target.id)
    assert p["delete_count"] == 1
    old.held = True
    db_session.commit()
    with pytest.raises(retention.StalePreview):
        svc.apply_for_job_target(job.id, target.id, preview_id=p["preview_id"])
    old.held = False
    job2 = Job(
        tag_id=job.tag_id,
        name="monthly",
        schedule_cron="0 0 * * *",
        retention_policy_json='{"rules":[{"unit":"day","window":31}]}',
    )
    db_session.add(job2)
    db_session.commit()
    add(0, owner=job2)
    assert svc.apply_for_job_target(job.id, target.id)["delete_count"] == 0
    assert Path(old.artifact_path).exists()


@pytest.mark.parametrize("event", ["policy", "owner", "reader", "inode", "corrupt"])
def test_manual_apply_rechecks_locked_snapshot(store, db_session, event):
    svc, add, job, target = store
    newest = add(0)
    add(9)
    old = add(18)
    decision = svc.apply_all(dry_run=True)
    assert decision["delete_count"] == 1
    if event == "policy":
        job.retention_policy_json = '{"rules":[{"unit":"day","window":5}]}'
    if event == "owner":
        job.enabled = False
    if event == "inode":
        path = Path(old.artifact_path)
        other = path.with_suffix(".replacement")
        other.write_bytes(path.read_bytes())
        other.replace(path)
    if event == "corrupt":
        Path(newest.artifact_path).write_bytes(b"broken")
    db_session.commit()
    lock = get_target_operation_lock(target.id)
    if event == "reader":
        lock.acquire()
    try:
        with pytest.raises(retention.StalePreview):
            svc.apply_all(preview_id=decision["preview_id"])
    finally:
        if event == "reader":
            lock.release()
    assert Path(old.artifact_path).exists()


def test_failed_expiry_halts_and_recovers_without_automatic_replay(store, monkeypatch):
    svc, add, job, target = store
    add(0)
    add(11)
    old = add(20)
    older = add(25)

    def failed(*args, **kwargs):
        raise OSError("private storage error")

    with monkeypatch.context() as scoped:
        scoped.setattr("app.services.expiry.os.unlink", failed)
        result = svc.apply_all()
    assert result["failed_count"] == 1 and result["delete_count"] == 0
    assert old.deletion_intent and Path(old.artifact_path + ".meta.json").exists()
    preview = svc.apply_all(dry_run=True)
    assert preview["reconcile_count"] == 1 and preview["delete_count"] == 0
    assert "private" not in str(result)
    assert svc.apply_all()["delete_count"] == 0
    assert old.deletion_intent is None
    assert Path(old.artifact_path).exists() and Path(older.artifact_path).exists()


@pytest.mark.parametrize("trigger", ["capture", "nightly"])
def test_automatic_expiry_positive_control(
    store, trigger, db_session, tmp_path, inline_capture, monkeypatch
):
    from types import SimpleNamespace

    from app.core import scheduler
    from app.core.plugins.artifacts import write_backup_bytes
    from app.models import MaintenanceJob, MaintenanceRun

    svc, add, job, target = store
    now = datetime.now(timezone.utc)
    job.schedule_cron = "0 0 1 1 *"
    db_session.add(
        MaintenanceJob(
            key="retention_cleanup_nightly",
            name="Cleanup",
            job_type="retention_cleanup",
            schedule_cron="0 3 * * *",
        )
    )
    db_session.commit()
    if trigger == "nightly":
        fresh = add(0)
        fresh.started_at = fresh.finished_at = now
        db_session.commit()
    prior = add(12)
    old = add(24)
    for age, row in [(12, prior), (24, old)]:
        row.started_at = row.finished_at = now - timedelta(days=age)
    db_session.commit()
    prior_id, old_id = prior.id, old.id
    if trigger == "nightly":
        monkeypatch.setattr("app.core.db.get_session", lambda: iter([db_session]))
        scheduler.nightly_retention_cleanup()
        assert db_session.query(MaintenanceRun).one().status == "success"
    else:
        plugin = SimpleNamespace(name="profilarr", version="1.0.0")

        async def backup(ctx):
            return {
                "artifact_path": str(
                    write_backup_bytes(
                        plugin, ctx, b"fresh", prefix="proof", suffix=".zip", backup_root=tmp_path
                    )
                )
            }

        plugin.backup = backup
        monkeypatch.setattr("app.core.capture.get_plugin", lambda _: plugin)
        result = scheduler.run_job_immediately(db_session, job.id)
        assert result.status == "success"
    db_session.expire_all()
    prior = db_session.get(TargetRun, prior_id)
    old = db_session.get(TargetRun, old_id)
    assert Path(prior.artifact_path).exists()
    assert old.expired_at and not Path(old.artifact_path).exists()


def test_most_recent_restore_proof_can_be_for_an_older_capture(store, db_session):
    svc, add, _, _ = store
    add(0)
    add(8)
    newer = add(12)
    older = add(40)
    newer.proven_at = NOW - timedelta(days=2)
    older.proven_at = NOW
    db_session.commit()
    result = svc.apply_all()
    assert not older.expired_at and Path(older.artifact_path).exists()
    assert result["delete_count"] == 1
    assert newer.expired_at


def test_only_readable_generation_survives_two_newer_damaged_copies(store):
    svc, add, _, _ = store
    newest = add(0)
    second = add(1)
    sole = add(10)
    Path(newest.artifact_path).unlink()
    Path(second.artifact_path).write_bytes(b"x" * second.artifact_bytes)
    before = Path(sole.artifact_path).read_bytes()
    assert svc.apply_all()["delete_count"] == 0
    assert Path(sole.artifact_path).read_bytes() == before
    assert not sole.expired_at and not sole.deletion_intent


def test_successful_retries_of_one_run_do_not_displace_previous_generation(store, db_session):
    svc, add, _, _ = store
    newest = add(0)
    retry = add(0)
    previous = add(14)
    # Import a contradictory ledger like an interrupted attempt. The two
    # rows have distinct file and generation IDs but one scheduled occurrence.
    retry.run_id = newest.run_id
    db_session.commit()
    assert svc.apply_all()["delete_count"] == 0
    assert Path(previous.artifact_path).exists()


def test_full_data_reads_scale_with_copies_not_deletion_pairs(store, monkeypatch):
    svc, add, _, _ = store
    add(0)
    for age in range(10, 18):
        add(age)
    reads = []
    original = hashlib.file_digest

    def counted(file, *args, **kwargs):
        reads.append(file.name)
        return original(file, *args, **kwargs)

    monkeypatch.setattr(hashlib, "file_digest", counted)
    assert svc.apply_all()["delete_count"] == 7
    assert len(reads) <= 9 + 7
