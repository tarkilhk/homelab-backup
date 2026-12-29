from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.core.capture import Failure
from app.domain.enums import (
    ProtectionGapReason,
    RunOperation,
    RunStatus,
    TargetRunOperation,
    TargetRunStatus,
)
from app.models import Group, Job, Run, Tag, Target, TargetRun, TargetTag
from app.services import storage
from app.services.protection import ProtectionSummaryService


def _target(db: Session, name: str, *, archived_at: datetime | None = None) -> Target:
    target = Target(
        name=name,
        slug=name.lower().replace(" ", "-"),
        plugin_name="dummy",
        plugin_config_json="{}",
        archived_at=archived_at,
    )
    db.add(target)
    db.flush()
    return target


def _job_covering(
    db: Session,
    target: Target,
    *,
    cron: str,
    name: str,
    archived_at: datetime | None = None,
) -> Job:
    tag = Tag(display_name=f"{name} tag")
    db.add(tag)
    db.flush()
    db.add(TargetTag(target_id=target.id, tag_id=tag.id, origin="DIRECT"))
    job = Job(
        tag_id=tag.id,
        name=name,
        schedule_cron=cron,
        enabled=True,
        created_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
        archived_at=archived_at,
    )
    db.add(job)
    db.flush()
    return job


def _attempt(
    db: Session,
    *,
    job: Job,
    target: Target,
    when: datetime,
    status: TargetRunStatus,
    valid_artifact: bool = False,
    run: Run | None = None,
    expired_at: datetime | None = None,
    deletion_intent: str | None = None,
) -> TargetRun:
    if run is None:
        run = Run(
            job_id=job.id,
            started_at=when,
            finished_at=when,
            status=status.value,
            operation=RunOperation.BACKUP.value,
        )
        db.add(run)
        db.flush()
    target_run = TargetRun(
        run_id=run.id,
        target_id=target.id,
        started_at=when,
        finished_at=when,
        status=status.value,
        operation=TargetRunOperation.BACKUP.value,
        message=None if status is TargetRunStatus.SUCCESS else "backup failed",
        artifact_path=f"/backups/{target.slug}/2026-08-14/artifact.tar" if valid_artifact else None,
        artifact_bytes=128 if valid_artifact else None,
        sha256="a" * 64 if valid_artifact else None,
        expired_at=expired_at,
        deletion_intent=deletion_intent,
    )
    db.add(target_run)
    db.flush()
    return target_run


def _fresh_observation(
    now: datetime,
    *,
    verified_ids: tuple[int, ...] = (),
    rejected: tuple[int, ...] = (),
    status: str = "ok",
    identity_ok: bool = True,
    writable: bool = True,
    empty: bool = False,
    scan_complete: bool = True,
) -> storage.RepositoryObservation:
    return storage.RepositoryObservation(
        observed_at=now,
        heartbeat_at=now,
        status=status,
        repository_identity_ok=identity_ok,
        writable=writable,
        empty=empty,
        free_bytes=(
            10_000_000 if identity_ok and status != "full" else (0 if status == "full" else None)
        ),
        total_bytes=20_000_000 if identity_ok else None,
        verified_target_run_ids=verified_ids,
        unverified_target_run_ids=rejected,
        scan_complete=scan_complete,
        duration_seconds=0.05,
        probe_error=None if status == "ok" else status,
    )


def test_summary_distinguishes_unscheduled_never_successful_missing_and_verified(
    db_session: Session,
) -> None:
    now = datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc)
    unscheduled = _target(db_session, "Unscheduled")
    never = _target(db_session, "Never")
    never_job = _job_covering(db_session, never, cron="0 0 * * *", name="Never job")
    missing = _target(db_session, "Missing")
    missing_job = _job_covering(db_session, missing, cron="* * * * *", name="Missing job")
    missing_attempt = _attempt(
        db_session,
        job=missing_job,
        target=missing,
        when=now - timedelta(minutes=5),
        status=TargetRunStatus.SUCCESS,
        valid_artifact=True,
    )
    healthy = _target(db_session, "Healthy")
    healthy_job = _job_covering(db_session, healthy, cron="0 0 * * *", name="Healthy job")
    healthy_attempt = _attempt(
        db_session,
        job=healthy_job,
        target=healthy,
        when=now - timedelta(minutes=5),
        status=TargetRunStatus.SUCCESS,
        valid_artifact=True,
    )
    invalid = _target(db_session, "Invalid artifact")
    invalid_job = _job_covering(db_session, invalid, cron="0 0 * * *", name="Invalid job")
    _attempt(
        db_session,
        job=invalid_job,
        target=invalid,
        when=now - timedelta(minutes=5),
        status=TargetRunStatus.SUCCESS,
        valid_artifact=False,
    )
    db_session.commit()

    obs = _fresh_observation(now, verified_ids=(missing_attempt.id, healthy_attempt.id))
    summaries = {
        row.target_id: row
        for row in ProtectionSummaryService(db_session).list_targets(
            now=now, tz_name="UTC", observation=obs
        )
    }

    assert summaries[unscheduled.id].gap_reason == ProtectionGapReason.NOT_SCHEDULED
    assert summaries[never.id].gap_reason == ProtectionGapReason.NEVER_SUCCEEDED
    assert summaries[missing.id].gap_reason == ProtectionGapReason.SCHEDULED_BACKUP_MISSING
    assert summaries[healthy.id].gap_reason is None
    assert summaries[invalid.id].gap_reason == ProtectionGapReason.NEVER_SUCCEEDED
    assert summaries[healthy.id].latest_success is not None
    assert summaries[healthy.id].latest_success.age_seconds == 300
    assert summaries[healthy.id].next_run_at is not None
    assert summaries[never.id].covering_jobs[0].job_id == never_job.id


def test_fresh_row_with_missing_file_never_counts_as_verified_success(
    db_session: Session,
) -> None:
    now = datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc)
    target = _target(db_session, "Ghost Backup")
    job = _job_covering(db_session, target, cron="0 0 * * *", name="Daily job")
    fresh_missing = _attempt(
        db_session,
        job=job,
        target=target,
        when=now - timedelta(minutes=2),
        status=TargetRunStatus.SUCCESS,
        valid_artifact=True,
    )
    db_session.commit()

    # Observation ran cleanly on an empty repository: fresh_missing.id is NOT verified
    obs = _fresh_observation(now, verified_ids=(), empty=True)
    summary = ProtectionSummaryService(db_session).list_targets(
        now=now, tz_name="UTC", observation=obs
    )[0]

    assert summary.latest_attempt is not None
    assert summary.latest_attempt.target_run_id == fresh_missing.id
    assert summary.latest_success is None
    assert summary.gap_reason == ProtectionGapReason.NEVER_SUCCEEDED


def test_protection_fails_closed_for_absent_stale_or_failed_observation(
    db_session: Session,
) -> None:
    now = datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc)
    target = _target(db_session, "Observed Target")
    job = _job_covering(db_session, target, cron="0 0 * * *", name="Daily job")
    attempt = _attempt(
        db_session,
        job=job,
        target=target,
        when=now - timedelta(minutes=5),
        status=TargetRunStatus.SUCCESS,
        valid_artifact=True,
    )
    db_session.commit()

    svc = ProtectionSummaryService(db_session)

    # Absent observation -> fail closed
    absent_summary = svc.list_targets(now=now, tz_name="UTC", observation=None)[0]
    assert absent_summary.latest_success is None
    assert absent_summary.gap_reason == ProtectionGapReason.EVIDENCE_UNAVAILABLE
    assert absent_summary.evidence_status == "never_observed"
    assert absent_summary.next_action is not None

    # Stale observation -> fail closed even if ID was previously verified
    stale_obs = _fresh_observation(now - timedelta(hours=2), verified_ids=(attempt.id,))
    stale_summary = svc.list_targets(now=now, tz_name="UTC", observation=stale_obs)[0]
    assert stale_summary.latest_success is None
    assert stale_summary.gap_reason == ProtectionGapReason.EVIDENCE_UNAVAILABLE
    assert stale_summary.evidence_status == "stale"

    # Wrong/absent/unreadable/timeout/incomplete scan -> fail closed
    for status_name, id_ok, scan_ok in [
        ("absent", False, False),
        ("wrong", False, False),
        ("unreadable", True, False),
        ("timeout", False, False),
    ]:
        bad_obs = _fresh_observation(
            now,
            verified_ids=(attempt.id,),
            status=status_name,
            identity_ok=id_ok,
            writable=False,
            scan_complete=scan_ok,
        )
        bad_summary = svc.list_targets(now=now, tz_name="UTC", observation=bad_obs)[0]
        assert bad_summary.latest_success is None
        assert bad_summary.gap_reason == ProtectionGapReason.EVIDENCE_UNAVAILABLE
        assert bad_summary.evidence_status == status_name
        assert bad_summary.next_action is not None


def test_protection_excludes_expired_deletion_intent_and_archived_entities(
    db_session: Session,
) -> None:
    now = datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc)
    active = _target(db_session, "Active")
    job = _job_covering(db_session, active, cron="0 0 * * *", name="Active job")
    expired_copy = _attempt(
        db_session,
        job=job,
        target=active,
        when=now - timedelta(minutes=5),
        status=TargetRunStatus.SUCCESS,
        valid_artifact=True,
        expired_at=now - timedelta(minutes=1),
    )
    intent_copy = _attempt(
        db_session,
        job=job,
        target=active,
        when=now - timedelta(minutes=10),
        status=TargetRunStatus.SUCCESS,
        valid_artifact=True,
        deletion_intent='{"fingerprint":"abc"}',
    )

    archived_target = _target(db_session, "Archived", archived_at=now - timedelta(days=1))
    _job_covering(db_session, archived_target, cron="0 0 * * *", name="Archived target job")

    only_archived_job_target = _target(db_session, "Archived Job Only")
    _job_covering(
        db_session,
        only_archived_job_target,
        cron="0 0 * * *",
        name="Archived job",
        archived_at=now - timedelta(days=1),
    )
    db_session.commit()

    # Even if expired/intent IDs appeared in observation, protection must reject them
    obs = _fresh_observation(now, verified_ids=(expired_copy.id, intent_copy.id))
    summaries = {
        row.target_id: row
        for row in ProtectionSummaryService(db_session).list_targets(
            now=now, tz_name="UTC", observation=obs
        )
    }

    assert archived_target.id not in summaries
    assert summaries[active.id].latest_success is None
    assert summaries[active.id].gap_reason == ProtectionGapReason.NEVER_SUCCEEDED
    assert summaries[only_archived_job_target.id].covering_jobs == []
    assert summaries[only_archived_job_target.id].gap_reason == ProtectionGapReason.NOT_SCHEDULED


def test_stale_running_job_for_nine_days_cannot_suppress_missed_schedule(
    db_session: Session,
) -> None:
    now = datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc)
    target = _target(db_session, "Stuck Target")
    job = _job_covering(db_session, target, cron="0 0 * * *", name="Daily job")
    old_success = _attempt(
        db_session,
        job=job,
        target=target,
        when=now - timedelta(days=10),
        status=TargetRunStatus.SUCCESS,
        valid_artifact=True,
    )
    stuck_run = Run(
        job_id=job.id,
        started_at=now - timedelta(days=9),
        status=RunStatus.RUNNING.value,
        operation=RunOperation.BACKUP.value,
    )
    db_session.add(stuck_run)
    db_session.flush()
    _attempt(
        db_session,
        job=job,
        target=target,
        when=now - timedelta(days=9),
        status=TargetRunStatus.RUNNING,
        run=stuck_run,
    )
    db_session.commit()

    obs = _fresh_observation(now, verified_ids=(old_success.id,))
    summary = ProtectionSummaryService(db_session).list_targets(
        now=now, tz_name="UTC", observation=obs
    )[0]
    assert summary.gap_reason == ProtectionGapReason.SCHEDULED_BACKUP_MISSING


def test_summary_uses_final_attempt_per_run_for_consecutive_failures(
    db_session: Session,
) -> None:
    now = datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc)
    target = _target(db_session, "Retry target")
    job = _job_covering(db_session, target, cron="0 0 * * *", name="Retry job")
    first = _attempt(
        db_session,
        job=job,
        target=target,
        when=now - timedelta(hours=3),
        status=TargetRunStatus.SUCCESS,
        valid_artifact=True,
    )
    _attempt(
        db_session,
        job=job,
        target=target,
        when=now - timedelta(hours=2),
        status=TargetRunStatus.FAILED,
    )
    retry_run = Run(
        job_id=job.id,
        started_at=now - timedelta(hours=1),
        finished_at=now - timedelta(hours=1),
        status=RunStatus.SUCCESS.value,
        operation=RunOperation.BACKUP.value,
    )
    db_session.add(retry_run)
    db_session.flush()
    _attempt(
        db_session,
        job=job,
        target=target,
        when=now - timedelta(hours=1, minutes=1),
        status=TargetRunStatus.FAILED,
        run=retry_run,
    )
    successful_retry = _attempt(
        db_session,
        job=job,
        target=target,
        when=now - timedelta(hours=1),
        status=TargetRunStatus.SUCCESS,
        valid_artifact=True,
        run=retry_run,
    )
    db_session.commit()

    obs = _fresh_observation(now, verified_ids=(first.id, successful_retry.id))
    summary = ProtectionSummaryService(db_session).list_targets(
        now=now, tz_name="UTC", observation=obs
    )[0]

    assert summary.latest_attempt is not None
    assert summary.latest_attempt.target_run_id == successful_retry.id
    assert summary.latest_attempt.status == TargetRunStatus.SUCCESS.value
    assert summary.consecutive_failures == 0


def test_missing_gap_waits_for_a_fresh_parent_run_to_finish(db_session: Session) -> None:
    now = datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc)
    target = _target(db_session, "In progress target")
    job = _job_covering(db_session, target, cron="* * * * *", name="In progress job")
    good = _attempt(
        db_session,
        job=job,
        target=target,
        when=now - timedelta(minutes=5),
        status=TargetRunStatus.SUCCESS,
        valid_artifact=True,
    )
    active_run = Run(
        job_id=job.id,
        started_at=now - timedelta(seconds=30),
        status=RunStatus.RUNNING.value,
        operation=RunOperation.BACKUP.value,
    )
    db_session.add(active_run)
    db_session.flush()
    _attempt(
        db_session,
        job=job,
        target=target,
        when=now - timedelta(seconds=20),
        status=TargetRunStatus.FAILED,
        run=active_run,
    )
    db_session.commit()

    obs = _fresh_observation(now, verified_ids=(good.id,))
    service = ProtectionSummaryService(db_session)
    summary = service.list_targets(now=now, tz_name="UTC", observation=obs)[0]
    assert summary.gap_reason is None

    active_run.status = RunStatus.FAILED.value
    active_run.finished_at = now
    db_session.add(active_run)
    db_session.commit()

    summary = service.list_targets(now=now, tz_name="UTC", observation=obs)[0]
    assert summary.gap_reason == ProtectionGapReason.SCHEDULED_BACKUP_MISSING


def test_expected_targets_file_evaluation(
    db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc)
    present = _target(db_session, "Alpha")
    job = _job_covering(db_session, present, cron="0 0 * * *", name="Alpha job")
    ok_copy = _attempt(
        db_session,
        job=job,
        target=present,
        when=now - timedelta(minutes=5),
        status=TargetRunStatus.SUCCESS,
        valid_artifact=True,
    )
    _target(db_session, "Archived Beta", archived_at=now - timedelta(days=1))
    db_session.commit()

    expected_file = tmp_path / "expected.json"
    expected_file.write_text(
        json.dumps(["alpha", "archived-beta", "never-registered"]), encoding="utf-8"
    )
    monkeypatch.setenv("HB_EXPECTED_TARGETS_FILE", str(expected_file))

    obs = _fresh_observation(now, verified_ids=(ok_copy.id,))
    svc = ProtectionSummaryService(db_session)
    summaries = svc.list_targets(now=now, tz_name="UTC", observation=obs)
    report = svc.evaluate_expected_targets(summaries)

    assert report.configured is True
    assert report.valid is True
    by_slug = {item.slug: item for item in report.items}
    assert by_slug["alpha"].present is True
    assert by_slug["alpha"].protected is True
    assert by_slug["alpha"].stale is False
    assert by_slug["archived-beta"].present is False
    assert by_slug["archived-beta"].stale is True
    assert by_slug["never-registered"].present is False
    assert by_slug["never-registered"].stale is True


def test_busy_retry_preserves_original_failure(db_session):
    now = datetime.now(timezone.utc)
    target = _target(db_session, "Lab")
    job = _job_covering(db_session, target, cron="0 1 * * *", name="Daily")
    failed = _attempt(
        db_session,
        job=job,
        target=target,
        when=now - timedelta(minutes=1),
        status=TargetRunStatus.FAILED,
    )
    _attempt(
        db_session, job=job, target=target, when=now, status=TargetRunStatus.SKIPPED, run=failed.run
    )
    summary = ProtectionSummaryService(db_session).list_targets(now=now)[0]
    assert summary.latest_attempt.target_run_id == failed.id
    assert summary.latest_attempt.status == "failed"
    assert summary.consecutive_failures == 1


def test_work_priority_uses_explicit_tags_and_audited_service_plugins(db_session: Session) -> None:
    work = Tag(display_name="Work")
    group = Group(name="Client systems")
    db_session.add_all([work, group])
    db_session.flush()
    for origin in ("DIRECT", "GROUP", "AUTO"):
        target = _target(db_session, origin)
        db_session.add(
            TargetTag(
                target=target,
                tag=work,
                origin=origin,
                source_group_id=group.id if origin == "GROUP" else None,
            )
        )
    plugins = {
        "invoiceninja",
        "invoiceninja_composite",
        "calcom",
        "gitea",
        "hindsight",
        "sftpgo",
        "speakr",
        "paperless",
        "monica",
        "standard_notes",
    }
    for plugin in plugins | {"mysql", "postgresql"}:
        _target(db_session, plugin).plugin_name = plugin
    db_session.commit()

    summaries = ProtectionSummaryService(db_session).list_targets(observation=None)
    assert {s.target_name for s in summaries if s.work} == plugins | {"DIRECT", "GROUP"}
    assert [s.work for s in summaries] == [True] * (len(plugins) + 2) + [False] * 3


def test_export_verification_restore_and_failure_are_independent(db_session: Session) -> None:
    now = datetime(2026, 8, 14, 12, tzinfo=timezone.utc)
    target = _target(db_session, "Files")
    job = _job_covering(db_session, target, cron="0 0 * * *", name="Daily")
    older, verified, pending = [
        _attempt(
            db_session,
            job=job,
            target=target,
            when=now - timedelta(minutes=n),
            status=TargetRunStatus.SUCCESS,
            valid_artifact=True,
        )
        for n in (8, 6, 4)
    ]
    older.proven_at = now - timedelta(minutes=2)
    verified.proven_at = now - timedelta(minutes=5)
    pending.proven_at = now + timedelta(seconds=1)
    failed = _attempt(
        db_session,
        job=job,
        target=target,
        when=now - timedelta(minutes=1),
        status=TargetRunStatus.FAILED,
    )
    failed.message = Failure.ACCESS.value
    failed.logs_text = "private details"
    db_session.commit()

    service = ProtectionSummaryService(db_session)
    observed = now - timedelta(minutes=5)
    obs = _fresh_observation(observed, verified_ids=(older.id, verified.id))
    summary = service.list_targets(now=now, observation=obs)[0]
    assert summary.latest_export_at == now - timedelta(minutes=4)
    assert summary.latest_verified_at == now - timedelta(minutes=6)
    assert summary.latest_verified_target_run_id == verified.id
    assert summary.last_verification_at == observed
    assert summary.last_restore_test_at == now - timedelta(minutes=2)
    assert summary.last_restore_target_run_id == older.id
    assert summary.verified_backup_tested_at == verified.proven_at.replace(tzinfo=timezone.utc)
    assert not summary.latest_export_rejected
    rejected = _fresh_observation(now, verified_ids=(verified.id,), rejected=(pending.id,))
    scanned = service.list_targets(now=now, observation=rejected)[0]
    assert scanned.latest_export_rejected
    assert scanned.latest_verified_target_run_id == verified.id
    assert "failed verification" in scanned.next_action
    assert summary.latest_attempt.message == Failure.ACCESS.value
    assert "private details" not in summary.model_dump_json()

    failed.message += " private details"
    older.expired_at = now
    verified.deletion_intent = "pending"
    db_session.commit()
    summary = service.list_targets(now=now, observation=obs)[0]
    assert summary.latest_attempt.message is None
    assert summary.latest_verified_at is summary.last_verification_at is None
    assert summary.last_restore_test_at is summary.last_restore_target_run_id is None


def test_future_or_stale_observer_cannot_verify_export(db_session: Session) -> None:
    now = datetime(2026, 8, 14, 12, tzinfo=timezone.utc)
    target = _target(db_session, "Reports")
    job = _job_covering(db_session, target, cron="0 0 * * *", name="Reports")
    valid, future = [
        _attempt(
            db_session,
            job=job,
            target=target,
            when=now + timedelta(seconds=n),
            status=TargetRunStatus.SUCCESS,
            valid_artifact=True,
        )
        for n in (-15, 10)
    ]
    db_session.commit()
    for offset in (-7200, -30, 1):
        obs = _fresh_observation(
            now + timedelta(seconds=offset), verified_ids=(valid.id, future.id)
        )
        summary = ProtectionSummaryService(db_session).list_targets(now=now, observation=obs)[0]
        assert summary.latest_export_at == now - timedelta(seconds=15)
        assert summary.latest_verified_at is summary.latest_success is None
        assert summary.last_verification_at is None


def test_billing_receipt_reports_original_cut_without_live_storage_claim(
    db_session: Session,
) -> None:
    now = datetime(2026, 8, 14, 12, tzinfo=timezone.utc)
    target = _target(db_session, "Billing")
    target.plugin_name = "invoiceninja_composite"
    job = _job_covering(db_session, target, cron="0 0 * * *", name="Billing")
    db_session.get_bind().update_execution_options(billing_pilot=(job.id, target.id))
    row = _attempt(
        db_session,
        job=job,
        target=target,
        when=now - timedelta(minutes=1),
        status=TargetRunStatus.SUCCESS,
    )
    row.artifact_bytes = 128
    row.sha256 = "a" * 64
    row.generation_id = "2924f5ad-83be-4bbe-bd41-cfcd7b4d157b"
    cut = now - timedelta(hours=3)
    receipt = dict(
        repository="b" * 64,
        snapshot_id="c" * 64,
        cut=cut.isoformat(),
        key_versions=["app-" + "d" * 64],
    )
    row.source_identity_json = json.dumps(receipt)
    db_session.commit()

    obs = _fresh_observation(now, verified_ids=(row.id,))
    service = ProtectionSummaryService(db_session)
    summary = service.list_targets(now=now, observation=obs)[0]
    assert summary.latest_success is None
    assert summary.latest_verified_at == summary.latest_export_at == cut
    assert summary.latest_verified_target_run_id == row.id
    assert summary.last_verification_at == now - timedelta(minutes=1)
    assert summary.last_restore_test_at is None
    assert summary.observed_at is None
    assert summary.evidence_status == "receipt_only"
    assert summary.gap_reason == ProtectionGapReason.EVIDENCE_UNAVAILABLE
    assert summary.next_run_at == datetime(2026, 8, 15, 0, tzinfo=timezone.utc)
    assert "/backups" not in summary.next_action
    assert receipt["snapshot_id"] not in summary.model_dump_json()

    failure = _attempt(db_session, job=job, target=target, when=now, status=TargetRunStatus.FAILED)
    failure.message = "Billing publication requires reconciliation"
    db_session.commit()
    summary = service.list_targets(now=now, observation=None)[0]
    assert summary.latest_attempt.message == failure.message
    assert summary.latest_verified_at == cut

    for invalid in (
        {"snapshot_id": "c" * 8},
        {"repository": "x" * 64},
        {"key_versions": []},
        {"cut": cut.replace(tzinfo=None).isoformat()},
        {"cut": now.isoformat()},
        {"cut": None},
        {"cut": "1234"},
    ):
        row.source_identity_json = json.dumps(receipt | invalid)
        summary = service.list_targets(now=now, observation=obs)[0]
        assert summary.latest_verified_at is summary.last_verification_at is None
        assert summary.latest_verified_target_run_id is summary.latest_export_at is None
        assert summary.evidence_status == "never_observed"

    db_session.add(
        TargetTag(target=_target(db_session, "Other"), tag_id=job.tag_id, origin="DIRECT")
    )
    db_session.commit()
    summary = service.list_targets(now=now, observation=obs)[0]
    assert summary.target_id == target.id
    assert summary.next_run_at is None
    assert summary.gap_reason == ProtectionGapReason.NOT_SCHEDULED
