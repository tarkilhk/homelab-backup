from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.db import Base
from app.core.plugins.base import BackupContext, BackupPlugin, RestoreContext
from app.core.plugins.sidecar import write_backup_sidecar
from app.core.scheduler import (
    _perform_target_run,
    nightly_retention_cleanup,
    run_job_immediately,
    scheduled_dispatch,
    scheduled_tick_with_session,
)
from app.core.target_locks import get_target_operation_lock
from app.domain.enums import MaintenanceJobType, RunStatus, TargetRunStatus
from app.models import Job, MaintenanceJob, MaintenanceRun, Run, Tag, Target, TargetRun, TargetTag
from app.services.jobs import _get_job_lock


class _ArtifactPlugin(BackupPlugin):
    def __init__(self, artifact_root: Path) -> None:
        super().__init__(name="postgresql")
        self.artifact_root = artifact_root

    async def validate_config(self, config: dict[str, Any]) -> bool:
        return True

    async def test(self, config: dict[str, Any]) -> bool:
        return True

    async def backup(self, context: BackupContext) -> dict[str, Any]:
        artifact_path = self.artifact_root / f"target-{context.target_id}.backup"
        artifact_path.write_bytes(f"backup:{context.target_id}".encode())
        write_backup_sidecar(str(artifact_path), self, context)
        return {"artifact_path": str(artifact_path)}

    async def restore(self, context: RestoreContext) -> dict[str, Any]:
        raise NotImplementedError

    async def get_status(self, context: BackupContext) -> dict[str, Any]:
        return {"status": "ready"}


@pytest.mark.parametrize("entry", ["post_capture", "maintenance", "nightly"])
def test_scheduler_respects_retention_suspension(
    inline_capture, entry, db_session, tmp_path, monkeypatch, caplog
) -> None:
    """Use the real retention service against an otherwise expired backup."""
    _database_profiles(tmp_path, monkeypatch)
    plugin = _ArtifactPlugin(tmp_path)
    target = Target(
        name="Billing",
        slug="billing",
        plugin_name=plugin.name,
        plugin_config_json='{"profile_id":"source-0"}',
    )
    job = Job(
        tag=Tag(display_name="invoices"),
        name="Billing backup",
        schedule_cron="0 2 * * *",
        retention_policy_json='{"rules":[{"unit":"day","window":7,"keep":1}]}',
    )
    maintenance = MaintenanceJob(
        key="retention_cleanup_nightly",
        job_type=MaintenanceJobType.RETENTION_CLEANUP.value,
        name="Nightly cleanup",
        schedule_cron="0 3 * * *",
    )
    db_session.add_all([target, job, maintenance])
    db_session.flush()
    db_session.add(TargetTag(target_id=target.id, tag_id=job.tag_id, origin="DIRECT"))
    old = tmp_path / "old.backup"
    old.write_bytes(b"old invoice")
    write_backup_sidecar(
        str(old),
        plugin,
        BackupContext(
            job_id=str(job.id),
            target_id=str(target.id),
            config={},
            metadata={"target_slug": target.slug},
        ),
    )
    sidecar = tmp_path / "old.backup.meta.json"
    metadata = sidecar.read_bytes()
    cut = datetime.now(timezone.utc) - timedelta(days=10)
    history = TargetRun(
        run=Run(job_id=job.id, status="success", started_at=cut),
        target_id=target.id,
        status="success",
        started_at=cut,
        artifact_path=str(old),
    )
    db_session.add(history)
    db_session.commit()
    history_id = history.id
    monkeypatch.setattr("app.core.db.get_session", lambda: iter([db_session]))
    monkeypatch.setattr("app.core.capture.get_plugin", lambda _name: plugin)

    if entry == "post_capture":
        with caplog.at_level(logging.INFO, logger="app.core.scheduler"):
            result = scheduled_tick_with_session(db_session, job.id)
        assert result["results"][0]["status"] == TargetRunStatus.SUCCESS.value
        assert (
            db_session.query(Run).order_by(Run.id.desc()).first().status == RunStatus.SUCCESS.value
        )
        assert "suspended" in caplog.text.lower()
    else:
        if entry == "maintenance":
            scheduled_dispatch("maintenance", maintenance.id)
        else:
            nightly_retention_cleanup()
        run = db_session.query(MaintenanceRun).one()
        assert run.status == RunStatus.SKIPPED.value
        assert run.finished_at is not None
        result = json.loads(run.result_json)
        assert result["deleted_count"] == 0
        assert result["suspension_reason"] == run.message
        assert "suspended" in run.message.lower()
        assert "storage" in run.message.lower()

    db_session.expire_all()
    assert db_session.get(TargetRun, history_id) is not None
    assert old.read_bytes() == b"old invoice"
    assert sidecar.read_bytes() == metadata


def test_scheduled_multi_target_run_persists_every_result(
    inline_capture,
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Concurrent targets must not share a SQLAlchemy Session."""

    engine = create_engine(
        f"sqlite:///{tmp_path / 'scheduler.db'}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    with session_factory() as setup:
        tag = Tag(display_name="concurrent")
        setup.add(tag)
        setup.flush()
        job = Job(
            tag_id=tag.id,
            name="Concurrent backup",
            schedule_cron="* * * * *",
            enabled=True,
        )
        setup.add(job)
        setup.flush()
        for index in range(5):
            target = Target(
                name=f"Target {index}",
                slug=f"target-{index}",
                plugin_name="postgresql",
                plugin_config_json=json.dumps({"profile_id": f"source-{index}"}),
            )
            setup.add(target)
            setup.flush()
            setup.add(TargetTag(target_id=target.id, tag_id=tag.id, origin="DIRECT"))
        setup.commit()
        job_id = int(job.id)

    _database_profiles(tmp_path, monkeypatch, count=5)
    plugin = _ArtifactPlugin(tmp_path / "artifacts")
    plugin.artifact_root.mkdir()
    monkeypatch.setattr("app.core.capture.get_plugin", lambda _name: plugin)

    with session_factory() as scheduler_session:
        summary = scheduled_tick_with_session(scheduler_session, job_id)

    assert summary["started"] is True
    assert len(summary["results"]) == 5
    assert {result["status"] for result in summary["results"]} == {TargetRunStatus.SUCCESS.value}

    with session_factory() as audit:
        runs = audit.query(Run).all()
        target_runs = audit.query(TargetRun).all()
        assert len(runs) == 1
        assert runs[0].status == RunStatus.SUCCESS.value
        assert len(target_runs) == 5
        assert len({target_run.id for target_run in target_runs}) == 5
        assert all(target_run.status == TargetRunStatus.SUCCESS.value for target_run in target_runs)
        identities = [
            json.loads(target_run.source_identity_json or "{}") for target_run in target_runs
        ]
        assert {identity["database"] for identity in identities} == {
            f"service_{index}" for index in range(5)
        }
        assert all(identity["user"] == "backup_reader" for identity in identities)
        assert all("password" not in identity for identity in identities)


def test_overlapping_schedule_persists_a_skipped_run(tmp_path: Path) -> None:
    """An overlapping scheduler dispatch must remain visible in the audit ledger."""

    engine = create_engine(f"sqlite:///{tmp_path / 'overlap.db'}")
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    with session_factory() as setup:
        tag = Tag(display_name="overlap")
        setup.add(tag)
        setup.flush()
        job = Job(
            tag_id=tag.id,
            name="Overlap",
            schedule_cron="* * * * *",
            enabled=True,
        )
        setup.add(job)
        setup.commit()
        job_id = int(job.id)

    lock = _get_job_lock(job_id)
    assert lock.acquire(blocking=False) is True
    try:
        with session_factory() as scheduler_session:
            summary = scheduled_tick_with_session(scheduler_session, job_id)
    finally:
        lock.release()

    assert summary == {"started": False, "reason": "overlap", "results": []}
    with session_factory() as audit:
        runs = audit.query(Run).all()
        assert len(runs) == 1
        assert runs[0].status == RunStatus.SKIPPED.value
        assert runs[0].finished_at is not None
        assert runs[0].message == "Skipped: previous run is still in progress"


def test_target_overlap_is_recorded_as_skipped(
    inline_capture,
    db_session,
    tmp_path: Path,
    monkeypatch,
) -> None:
    tag = Tag(display_name="target overlap")
    db_session.add(tag)
    db_session.flush()
    job = Job(
        tag_id=tag.id,
        name="Target overlap",
        schedule_cron="* * * * *",
        enabled=True,
    )
    target = Target(
        name="Busy target",
        slug="busy-target",
        plugin_name="postgresql",
        plugin_config_json='{"profile_id":"source-0"}',
    )
    run = Run(status="running", operation="backup")
    db_session.add_all([job, target, run])
    db_session.commit()
    plugin = _ArtifactPlugin(tmp_path / "busy-artifacts")
    plugin.artifact_root.mkdir()
    monkeypatch.setattr("app.core.capture.get_plugin", lambda _name: plugin)
    lock = get_target_operation_lock(int(target.id))
    assert lock.acquire(blocking=False)
    try:
        result = _perform_target_run(
            db_session,
            job,
            run,
            target_id=int(target.id),
        )
    finally:
        lock.release()

    assert result["status"] == TargetRunStatus.SKIPPED.value
    attempt = db_session.query(TargetRun).one()
    assert attempt.status == TargetRunStatus.SKIPPED.value


def test_scheduled_job_with_no_targets_persists_a_failed_run(tmp_path: Path) -> None:
    """An empty schedule must be a durable failure rather than a green no-op."""

    engine = create_engine(f"sqlite:///{tmp_path / 'no-targets.db'}")
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    with session_factory() as setup:
        tag = Tag(display_name="empty")
        setup.add(tag)
        setup.flush()
        job = Job(
            tag_id=tag.id,
            name="Empty backup",
            schedule_cron="* * * * *",
            enabled=True,
        )
        setup.add(job)
        setup.commit()
        job_id = int(job.id)

    with session_factory() as scheduler_session:
        summary = scheduled_tick_with_session(scheduler_session, job_id)

    assert summary == {"started": True, "reason": "no_targets", "results": []}
    with session_factory() as audit:
        run = audit.query(Run).one()
        assert run.status == RunStatus.FAILED.value
        assert run.finished_at is not None
        assert run.message == "Failed: no targets resolved for this job"


def test_scheduled_retry_persists_each_target_attempt(
    inline_capture,
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A retry must preserve both the failed attempt and the eventual success."""

    engine = create_engine(
        f"sqlite:///{tmp_path / 'retry.db'}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    with session_factory() as setup:
        tag = Tag(display_name="retry")
        setup.add(tag)
        setup.flush()
        job = Job(
            tag_id=tag.id,
            name="Retry backup",
            schedule_cron="* * * * *",
            enabled=True,
        )
        target = Target(
            name="Retry target",
            slug="retry-target",
            plugin_name="postgresql",
            plugin_config_json='{"profile_id":"source-0"}',
        )
        setup.add_all([job, target])
        setup.flush()
        setup.add(TargetTag(target_id=target.id, tag_id=tag.id, origin="DIRECT"))
        setup.commit()
        job_id = int(job.id)

    _database_profiles(tmp_path, monkeypatch)
    monkeypatch.setattr("app.core.scheduler.send_failure_email", lambda *_: None)
    plugin = _ArtifactPlugin(tmp_path / "retry-artifacts")
    plugin.artifact_root.mkdir()
    attempts = 0
    original_backup = plugin.backup

    async def fail_once(context: BackupContext) -> dict[str, Any]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient failure")
        return await original_backup(context)

    monkeypatch.setattr(plugin, "backup", fail_once)
    monkeypatch.setattr("app.core.capture.get_plugin", lambda _name: plugin)

    with session_factory() as scheduler_session:
        summary = scheduled_tick_with_session(scheduler_session, job_id)

    assert summary["results"][0]["status"] == TargetRunStatus.SUCCESS.value
    with session_factory() as audit:
        run = audit.query(Run).one()
        attempts_ledger = audit.query(TargetRun).order_by(TargetRun.id).all()
        assert run.status == RunStatus.SUCCESS.value
        assert [attempt.status for attempt in attempts_ledger] == [
            TargetRunStatus.FAILED.value,
            TargetRunStatus.SUCCESS.value,
        ]


def _database_profiles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int = 1) -> None:
    profiles = {
        f"source-{index}": {
            "plugin_name": "postgresql",
            "config": {
                "mode": "source",
                "host": "database.invalid",
                "port": 5432,
                "database": f"service_{index}",
                "user": "backup_reader",
                "password": "profile-private-marker",
            },
        }
        for index in range(count)
    }
    profiles["privileged"] = {"plugin_name": "vaultwarden", "config": {}}
    path = tmp_path / "profiles.json"
    path.write_text(json.dumps(profiles))
    monkeypatch.setenv("HB_PROFILES_FILE", str(path))


@pytest.mark.parametrize("scheduled", [False, True])
@pytest.mark.parametrize(
    ("plugin_name", "binding"),
    [
        ("postgresql", '{"password":"raw-private-marker"}'),
        ("postgresql", '{"profile_id":"source-0","host":"override.invalid"}'),
        ("vaultwarden", '{"profile_id":"privileged"}'),
        ("calcom", '{"profile_id":"source-0"}'),
        ("postgresql", '{"profile_id":"removed"}'),
    ],
)
def test_scheduler_rejects_unapproved_target_before_io(
    inline_capture, db_session, tmp_path, monkeypatch, scheduled, plugin_name, binding, caplog
) -> None:
    _database_profiles(tmp_path, monkeypatch)
    job = Job(tag=Tag(display_name="scope"), name="test", schedule_cron="0 2 * * *")
    target = Target(
        name="Source", slug="source", plugin_name=plugin_name, plugin_config_json=binding
    )
    db_session.add_all([target, job])
    db_session.flush()
    db_session.add(TargetTag(target_id=target.id, tag_id=job.tag_id, origin="DIRECT"))
    db_session.commit()
    calls = []
    monkeypatch.setattr("app.core.capture.get_plugin", lambda name: calls.append(name))
    monkeypatch.setattr("app.core.scheduler.send_failure_email", lambda *args: calls.append(args))
    with caplog.at_level(logging.INFO, logger="app.core.scheduler"):
        if scheduled:
            scheduled_tick_with_session(db_session, job.id)
        else:
            run_job_immediately(db_session, job.id)
    assert calls == []
    assert db_session.query(Run).one().status == "failed"
    attempts = db_session.query(TargetRun).all()
    assert attempts
    for result in attempts:
        assert result.status == "failed"
        assert "approved source" in result.message
        assert "raw-private-marker" not in result.logs_text
    assert "raw-private-marker" not in caplog.text


@pytest.mark.parametrize("scheduled", [False, True])
@pytest.mark.parametrize("error", [RuntimeError, KeyError, asyncio.CancelledError])
def test_capture_errors_are_private_across_logs_audit_results_and_email(
    inline_capture, db_session, tmp_path, monkeypatch, scheduled, error, caplog
) -> None:
    _database_profiles(tmp_path, monkeypatch)
    job = Job(tag=Tag(display_name="scope"), name="test", schedule_cron="0 2 * * *")
    target = Target(
        name="Source",
        slug="source",
        plugin_name="postgresql",
        plugin_config_json='{"profile_id":"source-0"}',
    )
    db_session.add_all([target, job])
    db_session.flush()
    db_session.add(TargetTag(target_id=target.id, tag_id=job.tag_id, origin="DIRECT"))
    db_session.commit()
    seen = []
    emails = []
    plugin = _ArtifactPlugin(tmp_path)

    async def fail(context: BackupContext) -> None:
        seen.append(context.config)
        raise error(f"exception-private-marker {context.config}")

    monkeypatch.setattr(plugin, "backup", fail)
    monkeypatch.setattr("app.core.capture.get_plugin", lambda name: plugin)
    monkeypatch.setattr("app.core.scheduler.send_failure_email", lambda *args: emails.append(args))
    with caplog.at_level(logging.INFO, logger="app.core.scheduler"):
        if scheduled:
            result = scheduled_tick_with_session(db_session, job.id)
        else:
            result = run_job_immediately(db_session, job.id)
    assert seen and all(c.get("password") == "profile-private-marker" for c in seen)
    assert emails
    run = db_session.query(Run).one()
    assert run.status == "failed"
    attempts = db_session.query(TargetRun).all()
    assert attempts and all(t.status == "failed" for t in attempts)
    audit = [(t.message, t.logs_text, t.source_identity_json) for t in attempts]
    evidence = repr(
        (
            caplog.text,
            [vars(r) for r in caplog.records],
            emails,
            result,
            run.message,
            run.logs_text,
            audit,
        )
    )
    for marker in (
        "profile-private-marker",
        "exception-private-marker",
        "Traceback",
        "config_keys",
    ):
        assert marker not in evidence
    assert all(r.exc_info is None for r in caplog.records)


def test_scheduled_worker_errors_do_not_escape_results_or_logs(
    db_session, monkeypatch, caplog
) -> None:
    job = Job(tag=Tag(display_name="scope"), name="test", schedule_cron="0 2 * * *")
    target = Target(
        name="Source",
        slug="source",
        plugin_name="profilarr",
        plugin_config_json='{"profile_id":"test"}',
    )
    db_session.add_all([target, job])
    db_session.flush()
    db_session.add(TargetTag(target_id=target.id, tag_id=job.tag_id, origin="DIRECT"))
    db_session.commit()

    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("worker-private-marker")

    monkeypatch.setattr("app.core.scheduler._perform_target_run", fail)
    with caplog.at_level(logging.INFO, logger="app.core.scheduler"):
        result = scheduled_tick_with_session(db_session, job.id)
    assert result["results"][0]["status"] == "failed"
    assert "worker-private-marker" not in repr((result, caplog.text))


def test_archived_job_cannot_be_dispatched(db_session) -> None:
    from app.core.scheduler import trigger_job_async

    job = Job(
        tag=Tag(display_name="scope"),
        name="old",
        schedule_cron="0 2 * * *",
        archived_at=datetime.now(timezone.utc),
    )
    db_session.add(job)
    db_session.commit()
    assert scheduled_tick_with_session(db_session, job.id)["started"] is False
    for start in (run_job_immediately, trigger_job_async):
        with pytest.raises(ValueError, match="Job not found"):
            start(db_session, job.id)
    assert not db_session.query(Run).count()


def test_archived_target_is_never_started(db_session, tmp_path, monkeypatch) -> None:
    _database_profiles(tmp_path, monkeypatch)
    job = Job(tag=Tag(display_name="scope"), name="test", schedule_cron="0 2 * * *")
    target = Target(
        name="Source",
        slug="source",
        plugin_name="postgresql",
        plugin_config_json='{"profile_id":"source-0"}',
        archived_at=datetime.now(timezone.utc),
    )
    run = Run(status="running", operation="backup")
    db_session.add_all([target, job, run])
    db_session.commit()
    calls = []
    monkeypatch.setattr("app.core.scheduler.send_failure_email", lambda *_: None)
    monkeypatch.setattr("app.core.scheduler.run_capture", lambda *args: calls.append(args))
    result = _perform_target_run(db_session, job, run, target_id=target.id)
    assert result["status"] == "failed"
    assert not calls


def test_stale_run_does_not_suppress_fresh_generation_and_retry_keeps_original_failure(
    db_session, tmp_path, monkeypatch, inline_capture
) -> None:
    _database_profiles(tmp_path, monkeypatch)
    job = Job(tag=Tag(display_name="scope"), name="test", schedule_cron="0 2 * * *")
    target = Target(
        name="Source",
        slug="source",
        plugin_name="postgresql",
        plugin_config_json='{"profile_id":"source-0"}',
    )
    db_session.add_all([target, job])
    db_session.flush()
    db_session.add(TargetTag(target_id=target.id, tag_id=job.tag_id, origin="DIRECT"))
    db_session.add(
        Run(
            job_id=job.id,
            status="running",
            started_at=datetime.now(timezone.utc) - timedelta(days=9),
        )
    )
    db_session.commit()
    plugin = _ArtifactPlugin(tmp_path)
    original = plugin.backup
    failures = [TimeoutError("private-marker"), PermissionError("private-marker")]

    async def backup(ctx: BackupContext) -> dict[str, Any]:
        assert get_target_operation_lock(int(ctx.target_id)).locked()
        if failures:
            raise failures.pop(0)
        return await original(ctx)

    monkeypatch.setattr(plugin, "backup", backup)
    monkeypatch.setattr("app.core.capture.get_plugin", lambda _: plugin)
    monkeypatch.setattr("app.core.scheduler.send_failure_email", lambda *_: None)
    summary = scheduled_tick_with_session(db_session, job.id)
    assert summary["started"] is True
    assert "deadline" in summary["results"][0]["error"]
    attempts = db_session.query(TargetRun).order_by(TargetRun.id).all()
    assert "deadline" in attempts[0].message
    assert "access denied" in attempts[1].message
    assert all("private-marker" not in attempt.logs_text for attempt in attempts)
    assert not get_target_operation_lock(target.id).locked()
    for index in range(2):
        plugin.artifact_root = tmp_path / str(index)
        plugin.artifact_root.mkdir()
        summary = scheduled_tick_with_session(db_session, job.id)
        assert summary["results"][0]["status"] == "success"
    captures = db_session.query(TargetRun).filter_by(status="success").all()
    assert len({row.generation_id for row in captures}) == 2
    assert all(len(row.generation_id) == 32 for row in captures)
    assert all(json.loads(row.source_identity_json)["profile_id"] == "source-0" for row in captures)


def test_wrong_repository_blocks_capture_before_plugin_load(
    db_session, tmp_path, monkeypatch, inline_capture
) -> None:
    _database_profiles(tmp_path, monkeypatch)
    job = Job(tag=Tag(display_name="scope"), name="test", schedule_cron="0 2 * * *")
    target = Target(
        name="Source",
        slug="source",
        plugin_name="postgresql",
        plugin_config_json='{"profile_id":"source-0"}',
    )
    run = Run(status="running", operation="backup")
    db_session.add_all([target, job, run])
    db_session.commit()
    calls = []

    def deny() -> Path:
        raise OSError("private-marker")

    monkeypatch.setattr("app.core.capture._repository", deny)
    monkeypatch.setattr("app.core.capture.get_plugin", lambda name: calls.append(name))
    monkeypatch.setattr("app.core.scheduler.send_failure_email", lambda *_: None)
    result = _perform_target_run(db_session, job, run, target_id=target.id)
    assert not calls
    assert result["status"] == "failed"
    assert "repository" in result["error"]
    assert "private-marker" not in result["error"]
    assert db_session.query(TargetRun).one().generation_id is None


def test_queued_backup_cannot_run_after_schedule_disabled(db_session):
    job = Job(
        tag=Tag(display_name="scope"), name="disabled", schedule_cron="0 2 * * *", enabled=False
    )
    db_session.add(job)
    db_session.commit()
    assert not scheduled_tick_with_session(db_session, job.id)["started"]
    assert not db_session.query(Run).count()
