"""Loss-safe expiry against a disposable store and real SQLAlchemy rows."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.plugins.artifacts import write_backup_bytes
from app.core.plugins.base import BackupContext
from app.models import Run, Target, TargetRun
from app.services import expiry

DATA = b"disposable backup"


@pytest.fixture
def point(db, tmp_path):
    root = tmp_path / "store"
    root.mkdir()
    target = Target(name="Work", slug="work", plugin_name="postgresql")
    path = Path(
        write_backup_bytes(
            SimpleNamespace(name=target.plugin_name, version="1"),
            BackupContext(job_id="1", target_id=target.slug, config={}),
            DATA,
            prefix="work",
            suffix=".dump",
            backup_root=root,
        )
    )
    copy = TargetRun(
        target=target,
        run=Run(status="success"),
        status="success",
        artifact_path=str(path),
        artifact_bytes=len(DATA),
        sha256=hashlib.sha256(DATA).hexdigest(),
    )
    db.add(copy)
    db.commit()
    return root, copy, target, path, Path(f"{path}.meta.json")


def test_inspection_checks_content_and_binds_both_inodes(point):
    root, copy, target, artifact, sidecar = point
    fingerprint = expiry.inspect_copy(root, copy, target)
    assert fingerprint and expiry.inspect_copy(root, copy, target) == fingerprint
    for path in (artifact, sidecar):
        replacement = path.with_suffix(".new")
        replacement.write_bytes(path.read_bytes())
        replacement.replace(path)
        changed = expiry.inspect_copy(root, copy, target)
        assert fingerprint != changed
        fingerprint = changed
    artifact.write_bytes(b"x" * len(DATA))
    with pytest.raises(ValueError):
        expiry.inspect_copy(root, copy, target)


def test_durable_intent_precedes_first_unlink_and_preserves_history(db, point, monkeypatch):
    root, copy, target, artifact, sidecar = point
    fingerprint = expiry.inspect_copy(root, copy, target)
    original = os.unlink
    calls = []
    committed = []
    from sqlalchemy import event

    @event.listens_for(db, "after_commit")
    def record_commit(session):
        committed.append((copy.deletion_intent, copy.expired_at))

    def observe(name, *, dir_fd):
        assert committed and committed[0][0] and committed[0][1] is None
        calls.append(name)
        if name == sidecar.name:
            assert not artifact.exists()
        original(name, dir_fd=dir_fd)

    monkeypatch.setattr(os, "unlink", observe)
    expiry.expire(db, root, copy, target, fingerprint)
    assert calls == [artifact.name, sidecar.name]
    assert not artifact.exists() and not sidecar.exists()
    assert copy.expired_at and copy.deletion_intent is None
    assert copy.artifact_path == str(artifact)
    assert db.get(Run, copy.run_id).status == "success"
    assert db.get(TargetRun, copy.id).status == "success"


@pytest.mark.parametrize("interrupted_at", ["artifact", "sidecar", "after_both"])
def test_interrupted_removal_never_retries_data_deletion(db, point, monkeypatch, interrupted_at):
    root, copy, target, artifact, sidecar = point
    original = os.unlink

    def interrupt(name, *, dir_fd):
        if (name == artifact.name and interrupted_at == "artifact") or (
            name == sidecar.name and interrupted_at == "sidecar"
        ):
            raise OSError("simulated failure")
        original(name, dir_fd=dir_fd)
        if name == sidecar.name:
            raise OSError("simulated failure")

    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", interrupt)
        with pytest.raises(OSError, match="simulated failure"):
            expiry.expire(db, root, copy, target, expiry.inspect_copy(root, copy, target))
    db.rollback()
    assert copy.deletion_intent and not copy.expired_at
    assert sidecar.exists() == (interrupted_at != "after_both")
    assert artifact.exists() == (interrupted_at == "artifact")
    expiry.reconcile(db, root, copy, target)
    expiry.reconcile(db, root, copy, target)
    assert copy.deletion_intent is None
    if interrupted_at == "artifact":
        assert artifact.read_bytes() == DATA and sidecar.exists()
        assert copy.expired_at is None
    else:
        assert copy.expired_at and not artifact.exists() and not sidecar.exists()


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("plugin_name", "other"),
        ("target_slug", "different"),
        ("artifact_path", "/elsewhere"),
        ("artifact_bytes", len(DATA) + 1),
        ("artifact_bytes", float(len(DATA))),
        ("sha256", "a" * 64),
    ],
)
def test_sidecar_must_agree_with_record_and_contents(point, key, value):
    root, copy, target, _, sidecar = point
    sidecar.write_text(json.dumps({**json.loads(sidecar.read_text()), key: value}))
    with pytest.raises(ValueError):
        expiry.inspect_copy(root, copy, target)


@pytest.mark.parametrize("bad", ["missing", "duplicate", "invalid", "too_deep"])
def test_sidecar_must_be_unambiguous_json(point, bad):
    root, copy, target, _, sidecar = point
    if bad == "missing":
        sidecar.unlink()
    elif bad == "duplicate":
        sidecar.write_text('{"plugin_name":"different",' + sidecar.read_text()[1:])
    elif bad == "too_deep":
        sidecar.write_text("[" * 2000 + "]" * 2000)
    else:
        sidecar.write_text("{")
    with pytest.raises((ValueError, OSError)):
        expiry.inspect_copy(root, copy, target)


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "directory", "fifo"])
@pytest.mark.parametrize("use_data", [True, False])
def test_requires_single_regular_files(db, point, kind, use_data):
    root, copy, target, artifact, sidecar = point
    fingerprint = expiry.inspect_copy(root, copy, target)
    path = artifact if use_data else sidecar
    original = root.parent / "original"
    path.rename(original)
    if kind == "symlink":
        path.symlink_to(original)
    elif kind == "hardlink":
        path.hardlink_to(original)
    elif kind == "fifo":
        os.mkfifo(path)
    else:
        path.mkdir()
        (path / "keep").write_bytes(DATA)
    with pytest.raises((ValueError, OSError)):
        expiry.expire(db, root, copy, target, fingerprint)
    assert original.exists() and path.exists()
    assert not copy.deletion_intent and not copy.expired_at


@pytest.mark.parametrize("unsafe", ["outside", "traversal", "linked_root", "linked_directory"])
def test_directory_walk_is_confined_to_the_original_tree(point, unsafe):
    root, copy, target, artifact, sidecar = point
    if unsafe in {"outside", "traversal"}:
        moved = root.parent / "other" / artifact.relative_to(root)
        moved.parent.mkdir(parents=True)
        artifact.rename(moved)
        copy.artifact_path = (
            str(moved) if unsafe == "outside" else str(root / ".." / moved.relative_to(root.parent))
        )
        body = {**json.loads(sidecar.read_text()), "artifact_path": copy.artifact_path}
        Path(f"{moved}.meta.json").write_text(json.dumps(body))
    else:
        directory = root if unsafe == "linked_root" else artifact.parent
        other = root.parent / "other"
        directory.rename(other)
        directory.symlink_to(other, target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        expiry.inspect_copy(root, copy, target)


@pytest.mark.parametrize("change", ["artifact", "sidecar", "hold"])
def test_rechecks_the_decision_after_commit(db, point, monkeypatch, change):
    root, copy, target, artifact, sidecar = point
    fingerprint = expiry.inspect_copy(root, copy, target)
    commit = db.commit

    def change_after_commit():
        commit()
        if change == "hold":
            copy.held = True
            commit()
        else:
            path = artifact if change == "artifact" else sidecar
            replacement = root / "new"
            replacement.write_bytes(path.read_bytes())
            replacement.replace(path)

    monkeypatch.setattr(db, "commit", change_after_commit)
    with pytest.raises(ValueError):
        expiry.expire(db, root, copy, target, fingerprint)
    with pytest.raises(ValueError):
        expiry.reconcile(db, root, copy, target)
    with pytest.raises(ValueError):
        expiry.expire(db, root, copy, target, fingerprint)
    assert artifact.read_bytes() == DATA and sidecar.exists()
    assert copy.deletion_intent and not copy.expired_at


def test_reconciliation_does_not_remove_replacement_sidecar(db, point, monkeypatch):
    root, copy, target, artifact, sidecar = point
    unlink = os.unlink

    def swap_sidecar(name, *, dir_fd):
        unlink(name, dir_fd=dir_fd)
        replacement = root / "new"
        replacement.write_bytes(sidecar.read_bytes())
        replacement.replace(sidecar)

    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", swap_sidecar)
        with pytest.raises(ValueError):
            expiry.expire(db, root, copy, target, expiry.inspect_copy(root, copy, target))
    with pytest.raises(ValueError):
        expiry.reconcile(db, root, copy, target)
    assert not artifact.exists() and sidecar.exists()
    assert copy.deletion_intent and not copy.expired_at


def test_unconfirmed_removal_preserves_the_sidecar(db, point, monkeypatch):
    root, copy, target, artifact, sidecar = point
    monkeypatch.setattr(os, "unlink", lambda *a, **kw: None)
    with pytest.raises(ValueError):
        expiry.expire(db, root, copy, target, expiry.inspect_copy(root, copy, target))
    assert artifact.read_bytes() == DATA and sidecar.exists()
    assert copy.deletion_intent and not copy.expired_at
