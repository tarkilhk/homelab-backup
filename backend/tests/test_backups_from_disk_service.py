"""Tests for BackupsFromDiskService."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.core.plugins.base import BackupPlugin
from app.models import Job, Run, Tag, Target, TargetRun
from app.services import storage
from app.services.backups_from_disk import BackupsFromDiskService

REPO_ID = "synthetic-disk-repo"


class MockBackupPlugin(BackupPlugin):
    """Mock plugin for service tests."""

    def __init__(self, name="test_plugin"):
        super().__init__(name=name, version="1.0.0")

    async def validate_config(self, config):
        return True

    async def test(self, config):
        return True

    async def backup(self, context):
        return {"artifact_path": "/tmp/test"}

    async def restore(self, context):
        return {"status": "ok"}

    async def get_status(self, context):
        return {"status": "ok"}


@pytest.fixture
def backup_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a temporary verified backup directory structure."""
    base = tmp_path / "backups"
    base.mkdir()
    (base / storage.REPOSITORY_ID_FILENAME).write_text(f"{REPO_ID}\n", encoding="utf-8")
    monkeypatch.setenv("HB_REPOSITORY_ID", REPO_ID)
    monkeypatch.setattr(storage, "REPOSITORY_ROOT", base)

    # Create structure: backups/target1/2025-01-15/artifact1.zip (no sidecar)
    target1_dir = base / "target1" / "2025-01-15"
    target1_dir.mkdir(parents=True)
    artifact1 = target1_dir / "pihole-backup-20250115T120000.zip"
    artifact1.write_bytes(b"test backup content")

    # Create structure: backups/target2/2025-01-16/artifact2.sql (with sidecar)
    target2_dir = base / "target2" / "2025-01-16"
    target2_dir.mkdir(parents=True)
    artifact2 = target2_dir / "postgresql-dump-20250116T130000.sql"
    artifact2.write_bytes(b"SQL dump content")

    sidecar2 = artifact2.with_suffix(".sql.meta.json")
    sidecar2.write_text(
        json.dumps(
            {
                "plugin_name": "postgresql",
                "plugin_version": "1.0.0",
                "target_slug": "target2",
                "created_at": "2025-01-16T13:00:00+00:00",
                "artifact_path": str(artifact2),
            }
        ),
        encoding="utf-8",
    )

    return base


def test_scan_backups_basic(backup_dir: Path, db_session: Session) -> None:
    """Test basic scanning of verified backup directory."""
    svc = BackupsFromDiskService(db_session)
    backups = svc.scan_backups(backup_base_path=str(backup_dir))

    assert len(backups) == 1

    # Artifact1 has no sidecar and is not exposed as recoverable.
    backup1 = next((b for b in backups if "pihole-backup" in b.artifact_path), None)
    assert backup1 is None

    # Check artifact2 (sidecar)
    backup2 = next((b for b in backups if "postgresql-dump" in b.artifact_path), None)
    assert backup2 is not None
    assert backup2.target_slug == "target2"
    assert backup2.date == "2025-01-16"
    assert backup2.plugin_name == "postgresql"
    assert backup2.metadata_source == "sidecar"


def test_scan_backups_includes_tracked(backup_dir: Path, db_session: Session) -> None:
    """A database row does not replace required recovery metadata."""
    tag = Tag(display_name="test")
    db_session.add(tag)
    db_session.flush()

    job = Job(name="test-job", tag_id=tag.id, enabled=True, schedule_cron="0 0 * * *")
    db_session.add(job)
    db_session.flush()

    target = Target(name="test-target", plugin_name="test_plugin", plugin_config_json="{}")
    db_session.add(target)
    db_session.flush()

    run = Run(job_id=job.id, status="success", operation="backup")
    db_session.add(run)
    db_session.flush()

    artifact1_path = str(
        backup_dir / "target1" / "2025-01-15" / "pihole-backup-20250115T120000.zip"
    )
    target_run = TargetRun(
        run_id=run.id,
        target_id=target.id,
        artifact_path=artifact1_path,
        status="success",
    )
    db_session.add(target_run)
    db_session.commit()

    svc = BackupsFromDiskService(db_session)
    backups = svc.scan_backups(backup_base_path=str(backup_dir))

    assert len(backups) == 1
    backup_paths = [b.artifact_path for b in backups]
    assert not any("pihole-backup" in p for p in backup_paths)
    assert any("postgresql-dump" in p for p in backup_paths)


def test_scan_backups_empty_verified_repository_returns_empty_list(
    tmp_path: Path, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_repo = tmp_path / "empty_repo"
    empty_repo.mkdir()
    (empty_repo / storage.REPOSITORY_ID_FILENAME).write_text(REPO_ID, encoding="utf-8")
    monkeypatch.setenv("HB_REPOSITORY_ID", REPO_ID)

    svc = BackupsFromDiskService(db_session)
    assert svc.scan_backups(backup_base_path=str(empty_repo)) == []


def test_scan_backups_absent_or_wrong_repository_fails(
    tmp_path: Path, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HB_REPOSITORY_ID", REPO_ID)
    svc = BackupsFromDiskService(db_session)

    with pytest.raises(storage.RepositoryError) as absent_exc:
        svc.scan_backups(backup_base_path=str(tmp_path / "missing"))
    assert absent_exc.value.code == "absent"

    wrong_repo = tmp_path / "wrong"
    wrong_repo.mkdir()
    (wrong_repo / storage.REPOSITORY_ID_FILENAME).write_text("other-id", encoding="utf-8")
    with pytest.raises(storage.RepositoryError) as wrong_exc:
        svc.scan_backups(backup_base_path=str(wrong_repo))
    assert wrong_exc.value.code == "wrong"


def test_scan_backups_permission_denied_midway_does_not_return_partial_results(
    backup_dir: Path, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When scanning hits a PermissionError midway, fail instead of returning partial results."""
    denied_dir = backup_dir / "target3" / "2025-01-17"
    denied_dir.mkdir(parents=True)

    original_iterdir = Path.iterdir

    def fail_on_target3(self: Path):
        if self == denied_dir:
            raise PermissionError("Permission denied midway")
        return original_iterdir(self)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", fail_on_target3)

        svc = BackupsFromDiskService(db_session)
        with pytest.raises(PermissionError, match="midway"):
            svc.scan_backups(backup_base_path=str(backup_dir))

    # Also verify real chmod 0000 when running non-root
    if os.geteuid() != 0:
        denied_dir.chmod(0o000)
        try:
            with pytest.raises(PermissionError):
                svc.scan_backups(backup_base_path=str(backup_dir))
        finally:
            denied_dir.chmod(0o755)
