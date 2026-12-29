from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from app.models import Job
from app.models import Tag as TagModel
from app.models import TargetTag, slugify
from app.services import GroupService, TagService, TargetService


def test_tag_service_create_normalizes_and_idempotent(db):
    svc = TagService(db)
    t1 = svc.create("  Prod  ")
    assert t1.slug == "prod"
    t2 = svc.create("PROD")
    assert t1.id == t2.id


def test_tag_service_delete_blocks_jobs_allows_auto(db):
    svc = TagService(db)
    # Create target and auto-tag via TargetService
    tsvc = TargetService(db)
    target = tsvc.create(name="alpha", profile_id="test")
    # Find the auto-tag
    auto_tt = (
        db.query(TargetTag)
        .filter(TargetTag.target_id == target.id, TargetTag.origin == "AUTO")
        .one()
    )
    auto_tag_id = auto_tt.tag_id
    # Deleting auto-tag should be allowed now
    assert svc.delete(auto_tag_id) is True

    # Create a manual tag and a job using it
    manual = svc.create("manual")
    db.add(Job(tag_id=manual.id, name="J", schedule_cron="* * * * *", enabled=True))
    db.commit()
    with pytest.raises(IntegrityError):
        svc.delete(manual.id)


def test_tag_service_can_delete_group_auto_tag(db):
    svc = TagService(db)
    gsvc = GroupService(db)
    # Create a group which auto-creates a tag and links it
    g = gsvc.create("Ops")
    # Resolve the group's auto-tag by slug
    tag = db.query(TagModel).filter(TagModel.slug == slugify("Ops")).one()
    # Deleting a group-created tag is allowed (not a target AUTO tag, no jobs)
    ok = svc.delete(tag.id)
    assert ok is True
    assert db.query(TagModel).filter(TagModel.id == tag.id).one_or_none() is None


def test_tag_service_does_not_hide_archived_slug_and_skips_archived_targets(db):
    from app.services import JobService

    svc = TagService(db)
    tsvc = TargetService(db)
    jsvc = JobService(db)

    # Normal tag named "Archived" is no longer hidden by the legacy sentinel filter
    archived_tag = svc.create("Archived")
    assert svc.get(archived_tag.id) is not None
    assert any(t.id == archived_tag.id for t in svc.list())

    # Archived target should not get a recreated auto-tag when listing tags
    tgt = tsvc.create(name="retired-app", profile_id="test")
    auto_tag = db.query(TagModel).filter(TagModel.slug == "retired-app").one()
    tsvc.delete(tgt.id)
    assert svc.delete(auto_tag.id) is True

    tags_after = svc.list()
    assert all(t.slug != "retired-app" for t in tags_after)

    # Deleting a tag still fails if referenced by an archived job (preserves history)
    hist_tag = svc.create("hist-tag")
    job = jsvc.create(tag_id=hist_tag.id, name="HistJob", schedule_cron="0 2 * * *")
    jsvc.delete(job.id)
    with pytest.raises(IntegrityError):
        svc.delete(hist_tag.id)
