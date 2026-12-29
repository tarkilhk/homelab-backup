from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Job, Run, Tag, Target, TargetRun, TargetTag
from app.services import GroupService, TargetService
from app.services.jobs import resolve_tag_to_targets


def test_target_create_creates_auto_tag_and_optional_group_propagation(db):
    gsvc = GroupService(db)
    tsvc = TargetService(db)
    g = gsvc.create("G")
    gsvc.add_tags(g.id, ["A", "B"])  # create tags and link group
    tgt = tsvc.create(name="svc", profile_id="test", group_id=g.id)
    # Has AUTO
    auto = (
        db.query(TargetTag)
        .filter(TargetTag.target_id == tgt.id, TargetTag.origin == "AUTO")
        .one_or_none()
    )
    assert auto is not None
    # Has GROUP for group's auto-tag plus A and B
    group_rows = (
        db.query(TargetTag)
        .filter(
            TargetTag.target_id == tgt.id,
            TargetTag.origin == "GROUP",
            TargetTag.source_group_id == g.id,
        )
        .all()
    )
    assert len(group_rows) == 3


def test_target_rename_updates_auto_tag_and_detects_collision(db):
    tsvc = TargetService(db)
    # Create two targets (auto-tags: x, y)
    t1 = tsvc.create(name="x", profile_id="test")
    t2 = tsvc.create(name="y", profile_id="test")

    # Rename t1 to collide with t2's auto tag
    with pytest.raises(IntegrityError):
        tsvc.rename(t1.id, "y")

    # Happy path rename
    updated = tsvc.rename(t1.id, "x-new")
    assert updated.name == "x-new"
    # Auto-tag should be normalized to x-new
    auto_tt = (
        db.query(TargetTag).filter(TargetTag.target_id == t1.id, TargetTag.origin == "AUTO").one()
    )
    auto_tag = db.get(Tag, auto_tt.tag_id)
    assert auto_tag is not None and auto_tag.slug == "x-new"


def test_target_move_and_remove_group_adjusts_only_group_origin(db):
    gsvc = GroupService(db)
    tsvc = TargetService(db)
    g1 = gsvc.create("G1")
    g2 = gsvc.create("G2")
    gsvc.add_tags(g1.id, ["A"])  # tag A
    gsvc.add_tags(g2.id, ["B"])  # tag B

    tgt = tsvc.create(name="svc", profile_id="test")
    # Attach a DIRECT tag
    direct_tag = db.query(Tag).filter(Tag.slug == "manual").one_or_none()
    if direct_tag is None:
        direct_tag = Tag(display_name="manual")
        db.add(direct_tag)
        db.commit()
        db.refresh(direct_tag)
    db.add(TargetTag(target_id=tgt.id, tag_id=direct_tag.id, origin="DIRECT"))
    db.commit()

    tsvc.move_to_group(tgt.id, g1.id)
    # Now move to g2
    tsvc.move_to_group(tgt.id, g2.id)
    # DIRECT must remain, GROUP from g1 removed, g2 added
    rows = db.query(TargetTag).filter(TargetTag.target_id == tgt.id).all()
    origins = sorted([(r.origin, r.source_group_id) for r in rows])
    assert ("DIRECT", None) in origins
    assert all(
        r.origin != "GROUP" or r.source_group_id == g2.id for r in rows if r.origin == "GROUP"
    )

    # Remove from group clears g2 origin rows
    tsvc.remove_from_group(tgt.id)
    rows = (
        db.query(TargetTag).filter(TargetTag.target_id == tgt.id, TargetTag.origin == "GROUP").all()
    )
    assert rows == []


def test_target_delete_without_history_archives_and_preserves_jobs(db: Session) -> None:
    gsvc = GroupService(db)
    tsvc = TargetService(db)

    group = gsvc.create("Apps")
    tgt = tsvc.create(name="clean-svc", profile_id="test", group_id=group.id)
    auto_tt = (
        db.query(TargetTag).filter(TargetTag.target_id == tgt.id, TargetTag.origin == "AUTO").one()
    )
    job = Job(tag_id=auto_tt.tag_id, name="Auto Schedule", schedule_cron="0 2 * * *", enabled=True)
    db.add(job)
    db.commit()
    db.refresh(job)

    tsvc.delete(tgt.id)

    persisted_target = db.get(Target, tgt.id)
    assert persisted_target is not None
    assert persisted_target.archived_at is not None
    assert tsvc.get(tgt.id) is None
    assert all(item.id != tgt.id for item in tsvc.list_targets())
    assert tsvc.list_enabled_job_names_for_target(tgt.id) == []
    persisted_job = db.get(Job, job.id)
    assert persisted_job is not None
    assert persisted_job.enabled is True
    assert resolve_tag_to_targets(db, job.tag_id) == []

    with pytest.raises(KeyError, match="target_not_found"):
        tsvc.delete(tgt.id)
    with pytest.raises(KeyError, match="target_not_found"):
        tsvc.delete(999999)


def test_target_delete_with_history_archives_and_preserves_history_and_jobs(
    db: Session,
) -> None:
    gsvc = GroupService(db)
    tsvc = TargetService(db)

    group = gsvc.create("Core")
    other_group = gsvc.create("Other")
    gsvc.add_tags(group.id, ["prod"])
    tgt = tsvc.create(name="db-main", profile_id="test", group_id=group.id)

    direct_tag = Tag(display_name="nightly")
    db.add(direct_tag)
    db.commit()
    db.refresh(direct_tag)
    db.add(TargetTag(target_id=tgt.id, tag_id=direct_tag.id, origin="DIRECT"))
    db.commit()

    auto_tt = (
        db.query(TargetTag).filter(TargetTag.target_id == tgt.id, TargetTag.origin == "AUTO").one()
    )
    prod_tag = db.query(Tag).filter(Tag.slug == "prod").one()

    auto_job = Job(tag_id=auto_tt.tag_id, name="Auto Job", schedule_cron="0 1 * * *", enabled=True)
    group_job = Job(tag_id=prod_tag.id, name="Group Job", schedule_cron="0 3 * * *", enabled=True)
    db.add_all([auto_job, group_job])
    db.commit()
    db.refresh(auto_job)
    db.refresh(group_job)

    run = Run(job_id=auto_job.id, status="success", operation="backup")
    db.add(run)
    db.commit()
    db.refresh(run)

    target_run = TargetRun(
        run_id=run.id,
        target_id=tgt.id,
        status="success",
        operation="backup",
        artifact_path="/backups/db-main/2026-01-01/dump.bin",
    )
    db.add(target_run)
    db.commit()
    db.refresh(target_run)

    assert tsvc.list_enabled_job_names_for_target(tgt.id) == ["Auto Job", "Group Job"]

    tsvc.delete(tgt.id)

    persisted_target = db.get(Target, tgt.id)
    assert persisted_target is not None
    assert persisted_target.archived_at is not None
    assert tsvc.get(tgt.id) is None
    assert all(item.id != tgt.id for item in tsvc.list_targets())

    # History stays attached to the original target and job
    persisted_run = db.get(Run, run.id)
    assert persisted_run is not None
    assert persisted_run.job_id == auto_job.id
    persisted_tr = db.get(TargetRun, target_run.id)
    assert persisted_tr is not None
    assert persisted_tr.target_id == tgt.id

    # Jobs stay intact and enabled, but archived target is skipped by tag resolution and schedules
    assert db.get(Job, auto_job.id) is not None and db.get(Job, auto_job.id).enabled is True
    assert db.get(Job, group_job.id) is not None and db.get(Job, group_job.id).enabled is True
    assert tsvc.list_enabled_job_names_for_target(tgt.id) == []
    assert resolve_tag_to_targets(db, auto_job.tag_id) == []
    assert resolve_tag_to_targets(db, group_job.tag_id) == []

    # Mutating operations on archived targets are refused
    with pytest.raises(KeyError, match="target_not_found"):
        tsvc.update(tgt.id, name="renamed-archived")
    with pytest.raises(KeyError, match="target_not_found"):
        tsvc.rename(tgt.id, "renamed-archived")
    with pytest.raises(KeyError, match="target_not_found"):
        tsvc.move_to_group(tgt.id, other_group.id)
    with pytest.raises(KeyError, match="target_not_found"):
        tsvc.remove_from_group(tgt.id)
    with pytest.raises(KeyError, match="target_not_found"):
        tsvc.delete(tgt.id)


@pytest.mark.asyncio
async def test_target_connectivity_rejects_archived_target(db: Session) -> None:
    tsvc = TargetService(db)
    tgt = tsvc.create(name="archived-probe", profile_id="test")
    tsvc.delete(tgt.id)

    with pytest.raises(KeyError, match="target_not_found"):
        await tsvc.test_connectivity(tgt.id)


def test_target_delete_with_failed_or_restore_history_archives_and_preserves_history(
    db: Session,
) -> None:
    tsvc = TargetService(db)

    # Target with failed backup history (no artifact path)
    failed_target = tsvc.create(name="failed-svc", profile_id="test")
    auto_tt = (
        db.query(TargetTag)
        .filter(TargetTag.target_id == failed_target.id, TargetTag.origin == "AUTO")
        .one()
    )
    job = Job(tag_id=auto_tt.tag_id, name="Fail Job", schedule_cron="0 2 * * *", enabled=True)
    db.add(job)
    db.commit()
    db.refresh(job)

    failed_run = Run(job_id=job.id, status="failed", operation="backup")
    db.add(failed_run)
    db.commit()
    db.refresh(failed_run)

    failed_tr = TargetRun(
        run_id=failed_run.id,
        target_id=failed_target.id,
        status="failed",
        operation="backup",
        artifact_path=None,
    )
    db.add(failed_tr)
    db.commit()

    tsvc.delete(failed_target.id)
    persisted_failed = db.get(Target, failed_target.id)
    assert persisted_failed is not None
    assert persisted_failed.archived_at is not None
    assert db.get(TargetRun, failed_tr.id) is not None
    assert db.get(TargetRun, failed_tr.id).target_id == failed_target.id

    # Target with restore-only history (file-based restore where Run.job_id is None)
    restore_target = tsvc.create(name="restore-svc", profile_id="test")
    restore_run = Run(job_id=None, status="success", operation="restore")
    db.add(restore_run)
    db.commit()
    db.refresh(restore_run)

    restore_tr = TargetRun(
        run_id=restore_run.id,
        target_id=restore_target.id,
        status="success",
        operation="restore",
    )
    db.add(restore_tr)
    db.commit()

    tsvc.delete(restore_target.id)
    persisted_restore = db.get(Target, restore_target.id)
    assert persisted_restore is not None
    assert persisted_restore.archived_at is not None
    assert db.get(Run, restore_run.id) is not None
    persisted_restore_tr = db.get(TargetRun, restore_tr.id)
    assert persisted_restore_tr is not None
    assert persisted_restore_tr.target_id == restore_target.id
