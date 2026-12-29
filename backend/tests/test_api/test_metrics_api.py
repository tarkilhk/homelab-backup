"""Tests for the Prometheus protection, storage, expected-target, and maintenance metrics contract."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.api.metrics import _sanitize_label_value, metrics
from app.domain.enums import RunOperation, RunStatus, TargetRunOperation, TargetRunStatus
from app.models import Job, MaintenanceJob, MaintenanceRun, Run, Tag, Target, TargetRun, TargetTag
from app.services import storage


def _target(db: Session, name: str) -> Target:
    target = Target(
        name=name,
        slug=name.lower().replace(" ", "-"),
        plugin_name="dummy",
        plugin_config_json="{}",
    )
    db.add(target)
    db.flush()
    return target


def _cover(db: Session, target: Target, name: str) -> Job:
    tag = Tag(display_name=f"{name} tag")
    db.add(tag)
    db.flush()
    db.add(TargetTag(target_id=target.id, tag_id=tag.id, origin="DIRECT"))
    job = Job(tag_id=tag.id, name=name, schedule_cron="0 0 * * *", enabled=True)
    db.add(job)
    db.flush()
    return job


def _attempt(
    db: Session,
    *,
    job: Job,
    target: Target,
    status: TargetRunStatus,
    valid_artifact: bool,
) -> TargetRun:
    when = datetime.now(timezone.utc) - timedelta(minutes=1)
    run = Run(
        job_id=job.id,
        started_at=when,
        finished_at=when,
        status=(
            RunStatus.SUCCESS.value if status is TargetRunStatus.SUCCESS else RunStatus.FAILED.value
        ),
        operation=RunOperation.BACKUP.value,
    )
    db.add(run)
    db.flush()
    tr = TargetRun(
        run_id=run.id,
        target_id=target.id,
        started_at=when,
        finished_at=when,
        status=status.value,
        operation=TargetRunOperation.BACKUP.value,
        artifact_path=f"/backups/{target.slug}/2026-12-29/artifact.tar" if valid_artifact else None,
        artifact_bytes=128 if valid_artifact else None,
        sha256="a" * 64 if valid_artifact else None,
    )
    db.add(tr)
    db.commit()
    return tr


def test_sanitize_label_value() -> None:
    assert _sanitize_label_value("back\\slash") == "back\\\\slash"
    assert _sanitize_label_value('double"quote') == 'double\\"quote'
    assert len(_sanitize_label_value("a" * 300)) == 200


def test_metrics_empty_contract(
    db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage, "STATE_DIR", tmp_path / "state")
    monkeypatch.delenv("HB_EXPECTED_TARGETS_FILE", raising=False)

    content = metrics(db_session)

    assert content.endswith("\n")
    assert "# HELP homelab_backup_target_covering_jobs" in content
    assert "# HELP homelab_backup_target_latest_attempt_info" in content
    assert "# HELP homelab_backup_target_last_success_timestamp_seconds" in content
    assert "# HELP homelab_backup_target_artifact_age_seconds" in content
    assert "# HELP homelab_backup_target_next_run_timestamp_seconds" in content
    assert "# HELP homelab_backup_target_consecutive_failures" in content
    assert "# HELP homelab_backup_target_gap_info" in content
    assert 'homelab_backup_repository_status_info{status="never_observed"} 1' in content
    assert "homelab_backup_observer_scan_fresh 0" in content
    assert "homelab_backup_repository_identity_ok 0" in content
    assert not any(line.startswith("homelab_backup_target_") for line in content.splitlines())


def test_metrics_export_verified_facts_and_never_touch_backup_fs(
    db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage, "STATE_DIR", tmp_path / "state")
    monkeypatch.delenv("HB_EXPECTED_TARGETS_FILE", raising=False)

    unscheduled = _target(db_session, 'Unscheduled "target"')
    healthy = _target(db_session, "Healthy target")
    healthy_job = _cover(db_session, healthy, "Healthy job")
    healthy_tr = _attempt(
        db_session,
        job=healthy_job,
        target=healthy,
        status=TargetRunStatus.SUCCESS,
        valid_artifact=True,
    )
    failed = _target(db_session, "Failed target")
    failed_job = _cover(db_session, failed, "Failed job")
    _attempt(
        db_session,
        job=failed_job,
        target=failed,
        status=TargetRunStatus.FAILED,
        valid_artifact=False,
    )

    now = datetime.now(timezone.utc)
    storage.save_observation(
        storage.RepositoryObservation(
            observed_at=now,
            heartbeat_at=now,
            status="ok",
            repository_identity_ok=True,
            writable=True,
            empty=False,
            free_bytes=5_000_000,
            total_bytes=10_000_000,
            verified_target_run_ids=(healthy_tr.id,),
            unverified_target_run_ids=(),
            scan_complete=True,
            duration_seconds=0.05,
            probe_error=None,
        )
    )

    # Scraping metrics must not touch /backups at all
    monkeypatch.setattr(
        storage,
        "repository_root",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("scrape touched backup fs")),
    )
    monkeypatch.setattr(
        storage,
        "_open_verified_root",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("scrape touched backup fs")),
    )

    content = metrics(db_session)

    assert (
        f'homelab_backup_target_covering_jobs{{target_id="{unscheduled.id}",'
        'target_name="Unscheduled \\"target\\"",target_slug="unscheduled-\\"target\\""} 0'
        in content
    )
    assert (
        f'homelab_backup_target_gap_info{{target_id="{unscheduled.id}",'
        'target_name="Unscheduled \\"target\\"",target_slug="unscheduled-\\"target\\"",'
        'reason="not_scheduled"} 1' in content
    )
    assert (
        f'homelab_backup_target_latest_attempt_info{{target_id="{healthy.id}",'
        'target_name="Healthy target",target_slug="healthy-target",status="success"} 1' in content
    )
    assert (
        f'homelab_backup_target_last_success_timestamp_seconds{{target_id="{healthy.id}",'
        'target_name="Healthy target",target_slug="healthy-target"}' in content
    )
    assert (
        f'homelab_backup_target_artifact_age_seconds{{target_id="{healthy.id}",'
        'target_name="Healthy target",target_slug="healthy-target"}' in content
    )
    assert (
        f'homelab_backup_target_consecutive_failures{{target_id="{failed.id}",'
        'target_name="Failed target",target_slug="failed-target"} 1' in content
    )
    assert (
        f'homelab_backup_target_gap_info{{target_id="{failed.id}",'
        'target_name="Failed target",target_slug="failed-target",reason="never_succeeded"} 1'
        in content
    )
    assert "homelab_backup_observer_scan_fresh 1" in content
    assert "homelab_backup_repository_identity_ok 1" in content
    assert "homelab_backup_repository_writable 1" in content
    assert "homelab_backup_repository_empty 0" in content
    assert "homelab_backup_repository_free_bytes 5000000" in content
    assert "homelab_backup_repository_verified_points 1" in content


def test_metrics_report_expected_targets_even_without_db_rows_and_maintenance_failures(
    db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage, "STATE_DIR", tmp_path / "state")
    expected_file = tmp_path / "expected_targets.json"
    expected_file.write_text(json.dumps(["expected-only", "healthy-svc"]), encoding="utf-8")
    monkeypatch.setenv("HB_EXPECTED_TARGETS_FILE", str(expected_file))

    healthy = _target(db_session, "Healthy svc")
    healthy_job = _cover(db_session, healthy, "Healthy job")
    healthy_tr = _attempt(
        db_session,
        job=healthy_job,
        target=healthy,
        status=TargetRunStatus.SUCCESS,
        valid_artifact=True,
    )

    # Stale running run (9 days old)
    stale_run = Run(
        job_id=healthy_job.id,
        started_at=datetime.now(timezone.utc) - timedelta(days=9),
        status=RunStatus.RUNNING.value,
        operation=RunOperation.BACKUP.value,
    )
    db_session.add(stale_run)

    # Maintenance job with persisted failed_count in result_json
    mjob = MaintenanceJob(
        key="retention_cleanup_nightly",
        job_type="retention_cleanup",
        name="Nightly Retention Cleanup",
        schedule_cron="0 3 * * *",
        enabled=True,
        visible_in_ui=True,
    )
    db_session.add(mjob)
    db_session.flush()
    db_session.add(
        MaintenanceRun(
            maintenance_job_id=mjob.id,
            started_at=datetime.now(timezone.utc) - timedelta(hours=2),
            finished_at=datetime.now(timezone.utc) - timedelta(hours=2),
            status="success",
            result_json=json.dumps({"failed_count": 0}),
        )
    )
    db_session.add(
        MaintenanceRun(
            maintenance_job_id=mjob.id,
            started_at=datetime.now(timezone.utc) - timedelta(minutes=5),
            finished_at=datetime.now(timezone.utc) - timedelta(minutes=5),
            status="partial",
            result_json=json.dumps({"failed_count": 4, "deleted_count": 1}),
        )
    )
    db_session.commit()

    now = datetime.now(timezone.utc)
    storage.save_observation(
        storage.RepositoryObservation(
            observed_at=now,
            heartbeat_at=now,
            status="ok",
            repository_identity_ok=True,
            writable=True,
            empty=False,
            free_bytes=9_000_000,
            total_bytes=10_000_000,
            verified_target_run_ids=(healthy_tr.id,),
            unverified_target_run_ids=(),
            scan_complete=True,
            duration_seconds=0.05,
            probe_error=None,
        )
    )

    content = metrics(db_session)

    assert "homelab_backup_expected_targets_configured 1" in content
    assert "homelab_backup_expected_targets_valid 1" in content
    assert 'homelab_backup_expected_target_present{target_slug="expected-only"} 0' in content
    assert 'homelab_backup_expected_target_protected{target_slug="expected-only"} 0' in content
    assert 'homelab_backup_expected_target_stale{target_slug="expected-only"} 1' in content
    assert 'homelab_backup_expected_target_present{target_slug="healthy-svc"} 1' in content
    assert 'homelab_backup_expected_target_protected{target_slug="healthy-svc"} 1' in content
    assert 'homelab_backup_expected_target_stale{target_slug="healthy-svc"} 0' in content
    assert "homelab_backup_stale_running_runs 1" in content
    assert (
        'homelab_backup_maintenance_last_run_failed_items{job_key="retention_cleanup_nightly",'
        'job_type="retention_cleanup"} 4' in content
    )


def test_metrics_report_invalid_expected_file_and_ignore_non_int_maintenance_failed_count(
    db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage, "STATE_DIR", tmp_path / "state")
    bad_expected = tmp_path / "bad_expected.json"
    bad_expected.write_text('{"not": "a list"}', encoding="utf-8")
    monkeypatch.setenv("HB_EXPECTED_TARGETS_FILE", str(bad_expected))

    mjob = MaintenanceJob(
        key="retention_cleanup_manual",
        job_type="retention_cleanup",
        name="Manual Retention Cleanup",
        schedule_cron="0 0 1 1 *",
        enabled=False,
        visible_in_ui=False,
    )
    db_session.add(mjob)
    db_session.flush()
    db_session.add(
        MaintenanceRun(
            maintenance_job_id=mjob.id,
            started_at=datetime.now(timezone.utc),
            finished_at=datetime.now(timezone.utc),
            status="failed",
            result_json=json.dumps({"failed_count": True}),
        )
    )
    db_session.commit()

    content = metrics(db_session)
    assert "homelab_backup_expected_targets_configured 1" in content
    assert "homelab_backup_expected_targets_valid 0" in content
    assert 'job_key="retention_cleanup_manual"' not in content
