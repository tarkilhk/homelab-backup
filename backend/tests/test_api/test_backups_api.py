"""Tests for backups from disk API endpoint."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.services import storage

REPO_ID = "synthetic-api-repo"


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

    # Create structure with sidecar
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


def test_list_backups_from_disk(client: TestClient, backup_dir: Path) -> None:
    """Test GET /api/v1/backups/from-disk endpoint."""
    resp = client.get("/api/v1/backups/from-disk")
    assert resp.status_code == 200

    data = resp.json()
    assert isinstance(data, list)
    assert len(data) == 1

    backup1 = next((b for b in data if "pihole-backup" in b["artifact_path"]), None)
    assert backup1 is None

    backup2 = next((b for b in data if "postgresql-dump" in b["artifact_path"]), None)
    assert backup2 is not None
    assert backup2["target_slug"] == "target2"
    assert backup2["date"] == "2025-01-16"
    assert backup2["plugin_name"] == "postgresql"
    assert backup2["metadata_source"] == "sidecar"
    assert backup2["file_size"] > 0


def test_list_backups_from_disk_empty(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Empty verified repository returns 200 and an empty list."""
    empty_dir = tmp_path / "empty_backups"
    empty_dir.mkdir()
    (empty_dir / storage.REPOSITORY_ID_FILENAME).write_text(REPO_ID, encoding="utf-8")
    monkeypatch.setenv("HB_REPOSITORY_ID", REPO_ID)
    monkeypatch.setattr(storage, "REPOSITORY_ROOT", empty_dir)

    resp = client.get("/api/v1/backups/from-disk")
    assert resp.status_code == 200
    assert resp.json() == []


def test_list_backups_from_disk_unavailable_and_midway_permission_denied_return_503(
    client: TestClient, backup_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing/wrong storage and midway permission errors return 503 instead of empty/partial lists."""
    # Midway permission denied
    denied_dir = backup_dir / "target3" / "2025-01-17"
    denied_dir.mkdir(parents=True)
    original_iterdir = Path.iterdir

    def deny(self: Path):
        if self == denied_dir:
            raise PermissionError("denied")
        return original_iterdir(self)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", deny)
        resp = client.get("/api/v1/backups/from-disk")
        assert resp.status_code == 503
        assert "denied" not in resp.text

    # Absent storage
    monkeypatch.setattr(storage, "REPOSITORY_ROOT", tmp_path / "nonexistent")
    resp = client.get("/api/v1/backups/from-disk")
    assert resp.status_code == 503

    # Wrong repository ID
    monkeypatch.setattr(storage, "REPOSITORY_ROOT", backup_dir)
    monkeypatch.setenv("HB_REPOSITORY_ID", "wrong-id")
    resp = client.get("/api/v1/backups/from-disk")
    assert resp.status_code == 503


@pytest.mark.parametrize("field", ["target_slug", "plugin_name", "created_at"])
def test_scan_does_not_publish_untrusted_sidecar_strings(client, backup_dir, field):
    meta = next(backup_dir.rglob("*.meta.json"))
    data = json.loads(meta.read_text())
    data[field] = "synthetic-private-marker"
    meta.write_text(json.dumps(data))
    response = client.get("/api/v1/backups/from-disk")
    assert response.status_code == 200
    assert "synthetic-private-marker" not in response.text
