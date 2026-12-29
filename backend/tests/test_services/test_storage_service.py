"""Focused tests for repository identity, writability, and bounded background observation."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import os
import stat
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.core.plugins.artifacts import write_backup_bytes
from app.core.plugins.base import BackupContext
from app.domain.enums import RunOperation, RunStatus, TargetRunOperation, TargetRunStatus
from app.models import Run, Target, TargetRun
from app.plugins.postgresql import PostgreSQLPlugin
from app.services import storage

REPO_ID = "synthetic-repo-01"
DATA = b"synthetic-verified-backup-payload"


def _make_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, repo_id: str = REPO_ID) -> Path:
    root = tmp_path / "backups"
    root.mkdir()
    (root / storage.REPOSITORY_ID_FILENAME).write_text(f"{repo_id}\n", encoding="utf-8")
    monkeypatch.setenv("HB_REPOSITORY_ID", repo_id)
    monkeypatch.setattr(storage, "REPOSITORY_ROOT", root)
    monkeypatch.setattr(storage, "STATE_DIR", tmp_path / "state")
    return root


def _make_verified_copy(
    db: Session, root: Path, *, slug: str = "app-db"
) -> tuple[Target, TargetRun]:
    target = Target(name=f"Target {slug}", slug=slug, plugin_name="postgresql")
    db.add(target)
    db.flush()
    path = Path(
        write_backup_bytes(
            PostgreSQLPlugin(name="postgresql"),
            BackupContext(job_id="1", target_id=slug, config={}, metadata={"target_slug": slug}),
            DATA,
            prefix="postgresql-dump",
            suffix=".dump",
            backup_root=root,
        )
    )
    now = datetime.now(timezone.utc)
    run = Run(
        started_at=now,
        finished_at=now,
        status=RunStatus.SUCCESS.value,
        operation=RunOperation.BACKUP.value,
    )
    db.add(run)
    db.flush()
    copy = TargetRun(
        run_id=run.id,
        target_id=target.id,
        started_at=now,
        finished_at=now,
        status=TargetRunStatus.SUCCESS.value,
        operation=TargetRunOperation.BACKUP.value,
        artifact_path=str(path),
        artifact_bytes=len(DATA),
        sha256=hashlib.sha256(DATA).hexdigest(),
    )
    db.add(copy)
    db.commit()
    return target, copy


def test_repository_root_requires_matching_plain_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_repo(tmp_path, monkeypatch)
    assert storage.repository_root() == root

    # Wrong env ID fails via OSError
    monkeypatch.setenv("HB_REPOSITORY_ID", "different-repo")
    with pytest.raises(OSError) as exc_info:
        storage.repository_root()
    assert isinstance(exc_info.value, storage.RepositoryError)
    assert exc_info.value.code == "wrong"

    # Unset env ID fails via OSError
    monkeypatch.delenv("HB_REPOSITORY_ID")
    with pytest.raises(OSError):
        storage.repository_root()


def test_repository_root_rejects_absent_symlink_empty_and_directory_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HB_REPOSITORY_ID", REPO_ID)

    # Absent directory
    missing = tmp_path / "missing"
    monkeypatch.setattr(storage, "REPOSITORY_ROOT", missing)
    with pytest.raises(storage.RepositoryError) as exc_info:
        storage.repository_root()
    assert exc_info.value.code == "absent"
    assert not missing.exists()

    # Symlinked root directory rejected
    real_root = tmp_path / "real"
    real_root.mkdir()
    (real_root / storage.REPOSITORY_ID_FILENAME).write_text(REPO_ID, encoding="utf-8")
    link_root = tmp_path / "link_root"
    link_root.symlink_to(real_root)
    monkeypatch.setattr(storage, "REPOSITORY_ROOT", link_root)
    with pytest.raises(storage.RepositoryError) as exc_info:
        storage.repository_root()
    assert exc_info.value.code == "wrong"

    # Missing marker file
    empty_dir = tmp_path / "no_marker"
    empty_dir.mkdir()
    monkeypatch.setattr(storage, "REPOSITORY_ROOT", empty_dir)
    with pytest.raises(storage.RepositoryError) as exc_info:
        storage.repository_root()
    assert exc_info.value.code == "absent"

    # Symlinked marker file rejected
    outside = tmp_path / "outside-id"
    outside.write_text(REPO_ID, encoding="utf-8")
    (empty_dir / storage.REPOSITORY_ID_FILENAME).symlink_to(outside)
    with pytest.raises(storage.RepositoryError) as exc_info:
        storage.repository_root()
    assert exc_info.value.code == "wrong"
    (empty_dir / storage.REPOSITORY_ID_FILENAME).unlink()

    # Empty marker file rejected
    (empty_dir / storage.REPOSITORY_ID_FILENAME).write_text("   \n", encoding="utf-8")
    with pytest.raises(storage.RepositoryError) as exc_info:
        storage.repository_root()
    assert exc_info.value.code == "wrong"
    (empty_dir / storage.REPOSITORY_ID_FILENAME).unlink()

    # Directory marker rejected
    (empty_dir / storage.REPOSITORY_ID_FILENAME).mkdir()
    with pytest.raises(storage.RepositoryError) as exc_info:
        storage.repository_root()
    assert exc_info.value.code == "wrong"


def test_require_writable_repository_refuses_creation_read_only_and_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Does not create absent root
    missing = tmp_path / "never-create"
    monkeypatch.setenv("HB_REPOSITORY_ID", REPO_ID)
    monkeypatch.setattr(storage, "REPOSITORY_ROOT", missing)
    with pytest.raises(storage.RepositoryError) as exc_info:
        storage.require_writable_repository()
    assert exc_info.value.code == "absent"
    assert not missing.exists()

    # Valid empty repo succeeds without creating any entries
    root = _make_repo(tmp_path, monkeypatch)
    before = sorted(p.name for p in root.iterdir())
    assert storage.require_writable_repository() == root
    assert sorted(p.name for p in root.iterdir()) == before

    # Read-only mount flag via statvfs is refused
    real_statvfs = os.statvfs
    st_rdonly = getattr(os, "ST_RDONLY", 1)

    def ro_statvfs(target: object) -> SimpleNamespace:
        real = real_statvfs(target)  # type: ignore[arg-type]
        return SimpleNamespace(
            f_frsize=real.f_frsize,
            f_bsize=real.f_bsize,
            f_blocks=real.f_blocks,
            f_bavail=real.f_bavail,
            f_files=real.f_files,
            f_favail=real.f_favail,
            f_flag=real.f_flag | st_rdonly,
        )

    with monkeypatch.context() as patch:
        patch.setattr(os, "statvfs", ro_statvfs)
        with pytest.raises(storage.RepositoryError) as exc_info:
            storage.require_writable_repository()
        assert exc_info.value.code == "read_only"

    # Full filesystem via statvfs is refused
    def full_statvfs(target: object) -> SimpleNamespace:
        real = real_statvfs(target)  # type: ignore[arg-type]
        return SimpleNamespace(
            f_frsize=4096,
            f_bsize=4096,
            f_blocks=1000,
            f_bavail=0,
            f_files=1000,
            f_favail=500,
            f_flag=0,
        )

    with monkeypatch.context() as patch:
        patch.setattr(os, "statvfs", full_statvfs)
        with pytest.raises(storage.RepositoryError) as exc_info:
            storage.require_writable_repository()
        assert exc_info.value.code == "full"

    # Directory mode 0555 refused as read_only (if non-root)
    if os.geteuid() != 0:
        root.chmod(0o555)
        try:
            assert storage.repository_root() == root
            with pytest.raises(storage.RepositoryError) as exc_info:
                storage.require_writable_repository()
            assert exc_info.value.code == "read_only"
        finally:
            root.chmod(0o755)


def test_probe_distinguishes_empty_absent_wrong_read_only_full_and_missing_file(
    db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_repo(tmp_path, monkeypatch)

    # Empty repository: identity ok, writable, empty=True, 0 verified
    empty_obs = storage.probe_repository_sync(root, [])
    assert empty_obs.status == "ok"
    assert empty_obs.repository_identity_ok is True
    assert empty_obs.writable is True
    assert empty_obs.empty is True
    assert empty_obs.scan_complete is True
    assert empty_obs.verified_target_run_ids == ()

    # Add a valid copy and a fresh row whose file is missing
    target, good_copy = _make_verified_copy(db_session, root, slug="good-svc")
    missing_target = Target(name="Missing File", slug="missing-file", plugin_name="postgresql")
    db_session.add(missing_target)
    db_session.flush()
    now = datetime.now(timezone.utc)
    bad_run = Run(started_at=now, finished_at=now, status="success", operation="backup")
    db_session.add(bad_run)
    db_session.flush()
    missing_copy = TargetRun(
        run_id=bad_run.id,
        target_id=missing_target.id,
        started_at=now,
        finished_at=now,
        status="success",
        operation="backup",
        artifact_path=str(root / "missing-file" / "2026-12-29" / "gone.dump"),
        artifact_bytes=128,
        sha256="a" * 64,
    )
    db_session.add(missing_copy)
    db_session.commit()

    candidates = storage.collect_probe_candidates(db_session)
    obs = storage.probe_repository_sync(root, candidates)
    assert obs.status == "ok"
    assert obs.empty is False
    assert obs.scan_complete is True
    assert obs.verified_target_run_ids == (good_copy.id,)
    assert missing_copy.id in obs.unverified_target_run_ids

    # Wrong repository ID -> identity failed, 0 verified
    monkeypatch.setenv("HB_REPOSITORY_ID", "wrong-id")
    wrong_obs = storage.probe_repository_sync(root, candidates)
    assert wrong_obs.status == "wrong"
    assert wrong_obs.repository_identity_ok is False
    assert wrong_obs.writable is False
    assert wrong_obs.verified_target_run_ids == ()
    monkeypatch.setenv("HB_REPOSITORY_ID", REPO_ID)

    # Absent repository
    absent_obs = storage.probe_repository_sync(tmp_path / "does-not-exist", candidates)
    assert absent_obs.status == "absent"
    assert absent_obs.repository_identity_ok is False
    assert absent_obs.writable is False
    assert absent_obs.verified_target_run_ids == ()

    # Read-only repository: identity ok, not writable, readable points still verified
    real_statvfs = os.statvfs
    st_rdonly = getattr(os, "ST_RDONLY", 1)
    with monkeypatch.context() as patch:
        patch.setattr(
            os,
            "statvfs",
            lambda t: SimpleNamespace(
                f_frsize=4096,
                f_bsize=4096,
                f_blocks=1000,
                f_bavail=500,
                f_files=1000,
                f_favail=500,
                f_flag=st_rdonly,
            ),
        )
        ro_obs = storage.probe_repository_sync(root, candidates)
    assert ro_obs.status == "read_only"
    assert ro_obs.repository_identity_ok is True
    assert ro_obs.writable is False
    assert ro_obs.verified_target_run_ids == (good_copy.id,)

    # Full repository: identity ok, not writable, free_bytes=0
    with monkeypatch.context() as patch:
        patch.setattr(
            os,
            "statvfs",
            lambda t: SimpleNamespace(
                f_frsize=4096,
                f_bsize=4096,
                f_blocks=1000,
                f_bavail=0,
                f_files=1000,
                f_favail=500,
                f_flag=0,
            ),
        )
        full_obs = storage.probe_repository_sync(root, candidates)
    assert full_obs.status == "full"
    assert full_obs.repository_identity_ok is True
    assert full_obs.writable is False
    assert full_obs.free_bytes == 0
    assert full_obs.verified_target_run_ids == (good_copy.id,)
    _ = real_statvfs


def test_collect_probe_candidates_excludes_expired_deletion_intent_and_archived(
    db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_repo(tmp_path, monkeypatch)
    active_target, active_copy = _make_verified_copy(db_session, root, slug="active")
    expired_target, expired_copy = _make_verified_copy(db_session, root, slug="expired")
    intent_target, intent_copy = _make_verified_copy(db_session, root, slug="intent")
    archived_target, archived_copy = _make_verified_copy(db_session, root, slug="archived")

    now = datetime.now(timezone.utc)
    expired_copy.expired_at = now
    intent_copy.deletion_intent = '{"fingerprint":"abc"}'
    archived_target.archived_at = now
    db_session.commit()

    ids = [c.id for c in storage.collect_probe_candidates(db_session)]
    assert ids == [active_copy.id]
    assert expired_copy.id not in ids
    assert intent_copy.id not in ids
    assert archived_copy.id not in ids
    _ = (active_target, expired_target, intent_target)


def test_atomic_save_and_load_observation_rejects_corrupt_and_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "db"
    monkeypatch.setattr(storage, "STATE_DIR", state_dir)

    assert storage.load_observation() is None

    now = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
    obs = storage.RepositoryObservation(
        observed_at=now,
        heartbeat_at=now,
        status="ok",
        repository_identity_ok=True,
        writable=True,
        empty=False,
        free_bytes=10_000_000,
        total_bytes=20_000_000,
        verified_target_run_ids=(7, 12),
        unverified_target_run_ids=(9,),
        scan_complete=True,
        duration_seconds=0.12,
        probe_error=None,
    )
    saved = storage.save_observation(obs)
    assert saved.exists()
    loaded = storage.load_observation()
    assert loaded == obs
    assert storage.is_observation_fresh(loaded, now=now + timedelta(seconds=60)) is True
    assert storage.is_observation_fresh(loaded, now=now + timedelta(seconds=600)) is False

    # Corrupt JSON fails closed (returns None)
    saved.write_text("{not-json", encoding="utf-8")
    assert storage.load_observation() is None

    # Symlink state file fails closed (returns None)
    real = tmp_path / "real.json"
    real.write_text(json.dumps({"status": "ok"}), encoding="utf-8")
    saved.unlink()
    saved.symlink_to(real)
    assert storage.load_observation() is None


def test_observe_once_runs_in_killable_subprocess_and_persists_state(
    db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_repo(tmp_path, monkeypatch)
    _, good_copy = _make_verified_copy(db_session, root, slug="subproc-svc")
    state_path = tmp_path / "state" / "storage_observation.json"

    obs = asyncio.run(
        storage.observe_once(
            db=db_session,
            root=root,
            state_path=state_path,
            timeout_seconds=10.0,
        )
    )
    assert obs.status == "ok"
    assert obs.repository_identity_ok is True
    assert obs.writable is True
    assert obs.verified_target_run_ids == (good_copy.id,)
    assert storage.load_observation(state_path=state_path) == obs


def test_observe_once_kills_hung_probe_subprocess_on_deadline(
    db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_repo(tmp_path, monkeypatch)
    state_path = tmp_path / "state" / "storage_observation.json"
    pid_file = tmp_path / "hung.pid"

    hung_cmd = [
        sys.executable,
        "-c",
        f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)",
    ]

    obs = asyncio.run(
        storage.observe_once(
            db=db_session,
            root=root,
            state_path=state_path,
            timeout_seconds=0.3,
            probe_command=hung_cmd,
        )
    )
    assert obs.status == "timeout"
    assert obs.repository_identity_ok is False
    assert obs.writable is False
    assert obs.scan_complete is False
    assert obs.verified_target_run_ids == ()
    assert obs.heartbeat_at is not None
    assert storage.load_observation(state_path=state_path) == obs

    if pid_file.exists():
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)


def test_run_observer_persists_heartbeat_and_exits_cleanly_when_cancelled(
    db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_repo(tmp_path, monkeypatch)
    state_path = tmp_path / "state" / "storage_observation.json"

    async def exercise() -> None:
        task = asyncio.create_task(
            storage.run_observer(
                interval_seconds=60.0,
                timeout_seconds=10.0,
                session_factory=lambda: db_session,
                root=root,
                state_path=state_path,
                close_session=False,
            )
        )
        # Wait briefly for the initial observation file to appear
        for _ in range(100):
            if state_path.exists():
                break
            await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(exercise())
    loaded = storage.load_observation(state_path=state_path)
    assert loaded is not None
    assert loaded.status == "ok"
    assert loaded.empty is True
    assert loaded.heartbeat_at is not None


@pytest.mark.parametrize(
    ("change", "status"), [("replacement", "wrong"), ("marker", "wrong"), ("loss", "absent")]
)
def test_probe_discards_verified_copies_if_repository_changes_during_scan(
    db_session: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    status: str,
) -> None:
    root = _make_repo(tmp_path, monkeypatch)
    _, first = _make_verified_copy(db_session, root, slug="svc-a")
    _, last = _make_verified_copy(db_session, root, slug="svc-b")
    candidates = storage.collect_probe_candidates(db_session)
    real_inspect = storage.expiry.inspect_copy
    inspected: list[int] = []

    def change_after_last_read(base: Path, copy: TargetRun, target: Target, *, root_fd: int) -> str:
        fingerprint = real_inspect(base, copy, target, root_fd=root_fd)
        inspected.append(copy.id)
        if copy.id == last.id:
            if change == "marker":
                (root / storage.REPOSITORY_ID_FILENAME).write_text("unrelated")
            else:
                root.rename(tmp_path / "detached")
                if change == "replacement":
                    root.mkdir()
                    (root / storage.REPOSITORY_ID_FILENAME).write_text(REPO_ID)
        return fingerprint

    monkeypatch.setattr(storage.expiry, "inspect_copy", change_after_last_read)
    obs = storage.probe_repository_sync(root, candidates)
    assert inspected == [first.id, last.id]
    assert obs.status == obs.probe_error == status
    assert not obs.repository_identity_ok and not obs.writable and not obs.scan_complete
    assert not obs.empty and obs.free_bytes is None and obs.total_bytes is None
    assert obs.verified_target_run_ids == ()
    assert obs.unverified_target_run_ids == (first.id, last.id)


def test_probe_marks_scan_incomplete_when_permission_denied_midway(
    db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_repo(tmp_path, monkeypatch)
    _, good_copy = _make_verified_copy(db_session, root, slug="svc-a")
    _, denied_copy = _make_verified_copy(db_session, root, slug="svc-b")

    candidates = storage.collect_probe_candidates(db_session)
    real_inspect = storage.expiry.inspect_copy

    def deny_second(r: Path, copy: TargetRun, target: Target, *, root_fd: int) -> str:
        if copy.id == denied_copy.id:
            raise PermissionError("permission denied midway")
        return real_inspect(r, copy, target, root_fd=root_fd)

    monkeypatch.setattr(storage.expiry, "inspect_copy", deny_second)
    obs = storage.probe_repository_sync(root, candidates)
    assert obs.scan_complete is False
    assert obs.status == "unreadable"
    assert good_copy.id in obs.verified_target_run_ids
    assert denied_copy.id in obs.unverified_target_run_ids
    assert denied_copy.id not in obs.verified_target_run_ids


def test_unexpected_unicode_marker_is_wrong_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_repo(tmp_path, monkeypatch)
    (root / storage.REPOSITORY_ID_FILENAME).write_text("unrelated-备份")
    with pytest.raises(storage.RepositoryError) as caught:
        storage.repository_root()
    assert caught.value.code == "wrong"


@pytest.mark.parametrize("cancel", [False, True])
@pytest.mark.asyncio
async def test_observation_stops_process_group_on_deadline_or_cancellation(
    db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    root = _make_repo(tmp_path, monkeypatch)
    marker = tmp_path / "child"
    code = """
import os, signal, sys, time
from pathlib import Path
leader = os.getpid()
if os.fork() == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    Path(sys.argv[1]).write_text(f"{leader} {os.getpgrp()} {os.getpid()}")
time.sleep(3)
"""
    task = asyncio.create_task(
        storage.observe_once(
            db=db_session,
            root=root,
            state_path=tmp_path / "observation.json",
            timeout_seconds=10.0 if cancel else 0.4,
            probe_command=[sys.executable, "-c", code, str(marker)],
        )
    )
    for _ in range(100):
        if marker.exists() and marker.stat().st_size:
            break
        await asyncio.sleep(0.01)
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        assert (await task).status == "timeout"
    leader, group, child = map(int, marker.read_text().split())
    assert group == leader
    with pytest.raises(ProcessLookupError):
        os.kill(leader, 0)
    # An orphan may remain briefly as a zombie pending reaping by init.
    stat = Path(f"/proc/{child}/stat")
    assert not stat.exists() or stat.read_text().split()[2] == "Z"


def test_probe_reads_pinned_root_even_during_transient_swap(
    db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_repo(tmp_path, monkeypatch)
    _, copy = _make_verified_copy(db_session, root, slug="svc-a")
    original = storage.expiry.inspect_copy

    def swap(base: Path, row: TargetRun, target: Target, *, root_fd: int) -> str:
        detached = root.rename(tmp_path / "detached")
        root.mkdir()
        try:
            return original(base, row, target, root_fd=root_fd)
        finally:
            root.rmdir()
            detached.rename(root)

    monkeypatch.setattr(storage.expiry, "inspect_copy", swap)
    obs = storage.probe_repository_sync(root, storage.collect_probe_candidates(db_session))
    assert obs.verified_target_run_ids == (copy.id,)
