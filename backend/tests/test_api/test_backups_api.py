"""Tests for backups from disk API endpoint."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.services import backups_from_disk, storage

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
    # Real filesystem permission denials across the scan subprocess boundary
    denied_dir = backup_dir / "target3" / "2025-01-17"
    denied_dir.mkdir(parents=True)
    artifact2 = backup_dir / "target2" / "2025-01-16" / "postgresql-dump-20250116T130000.sql"
    sidecar2 = (
        backup_dir / "target2" / "2025-01-16" / "postgresql-dump-20250116T130000.sql.meta.json"
    )

    if os.geteuid() != 0:
        denied_dir.chmod(0o000)
        try:
            resp = client.get("/api/v1/backups/from-disk")
            assert resp.status_code == 503
            assert "target2" not in resp.text
            assert str(denied_dir) not in resp.text
        finally:
            denied_dir.chmod(0o755)

        artifact2.chmod(0o000)
        try:
            resp = client.get("/api/v1/backups/from-disk")
            assert resp.status_code == 503
            assert "target2" not in resp.text
        finally:
            artifact2.chmod(0o644)

        sidecar2.chmod(0o000)
        try:
            resp = client.get("/api/v1/backups/from-disk")
            assert resp.status_code == 503
            assert "target2" not in resp.text
        finally:
            sidecar2.chmod(0o644)

    # Absent storage
    monkeypatch.setattr(storage, "REPOSITORY_ROOT", tmp_path / "nonexistent")
    resp = client.get("/api/v1/backups/from-disk")
    assert resp.status_code == 503

    # Wrong repository ID
    monkeypatch.setattr(storage, "REPOSITORY_ROOT", backup_dir)
    monkeypatch.setenv("HB_REPOSITORY_ID", "wrong-id")
    resp = client.get("/api/v1/backups/from-disk")
    assert resp.status_code == 503


def test_list_backups_from_disk_deadline_kills_subprocess_and_returns_503(
    client: TestClient, backup_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hung disk scan subprocess is killed at its deadline and returns HTTP 503."""
    pid_file = tmp_path / "hung_scan.pid"
    hung_cmd = (
        sys.executable,
        "-c",
        (
            "import os, time; from pathlib import Path; "
            f"Path({str(pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8'); "
            "time.sleep(60)"
        ),
    )
    monkeypatch.setattr(backups_from_disk, "SCAN_SUBPROCESS_COMMAND", hung_cmd)
    monkeypatch.setenv("HB_DISK_SCAN_TIMEOUT_SECONDS", "0.5")

    started = time.monotonic()
    resp = client.get("/api/v1/backups/from-disk")
    elapsed = time.monotonic() - started

    assert resp.status_code == 503
    assert elapsed < 5.0
    assert pid_file.exists()
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid, 0)


def test_list_backups_from_disk_ignores_http_root_override(
    client: TestClient, backup_dir: Path, tmp_path: Path
) -> None:
    """HTTP query parameters cannot override the server-configured repository root."""
    other_root = tmp_path / "other"
    other_root.mkdir()
    resp = client.get(
        "/api/v1/backups/from-disk",
        params={"backup_base_path": str(other_root), "root": str(other_root)},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["artifact_path"].startswith(str(backup_dir))


@pytest.mark.parametrize("field", ["target_slug", "plugin_name", "created_at"])
def test_scan_does_not_publish_untrusted_sidecar_strings(client, backup_dir, field):
    meta = next(backup_dir.rglob("*.meta.json"))
    data = json.loads(meta.read_text())
    data[field] = "synthetic-private-marker"
    meta.write_text(json.dumps(data))
    response = client.get("/api/v1/backups/from-disk")
    assert response.status_code == 200
    assert "synthetic-private-marker" not in response.text
