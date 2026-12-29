from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.services import storage


def test_protection_endpoint_reports_every_target_without_touching_backup_fs(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(
        storage,
        "repository_root",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("API touched backup storage")),
    )

    response = client.post(
        "/api/v1/targets/",
        json={
            "name": "Protection API target",
            "profile_id": "test",
        },
    )
    assert response.status_code == 201
    target_id = response.json()["id"]

    response = client.get("/api/v1/protection/targets")

    assert response.status_code == 200
    assert response.json() == [
        {
            "target_id": target_id,
            "target_name": "Protection API target",
            "target_slug": "protection-api-target",
            "plugin_name": "profilarr",
            "work": False,
            "latest_export_at": None,
            "latest_export_rejected": False,
            "verified_backup_tested_at": None,
            "latest_verified_at": None,
            "latest_verified_target_run_id": None,
            "last_verification_at": None,
            "last_restore_test_at": None,
            "last_restore_target_run_id": None,
            "covering_jobs": [],
            "latest_attempt": None,
            "latest_success": None,
            "next_run_at": None,
            "consecutive_failures": 0,
            "gap_reason": "not_scheduled",
            "evidence_status": "never_observed",
            "observed_at": None,
            "next_action": "Wait for the background storage observer to complete its first scan.",
        }
    ]

    # Once a fresh empty observation is persisted, evidence_status becomes ok
    now = datetime.now(timezone.utc)
    storage.save_observation(
        storage.RepositoryObservation(
            observed_at=now,
            heartbeat_at=now,
            status="ok",
            repository_identity_ok=True,
            writable=True,
            empty=True,
            free_bytes=10_000,
            total_bytes=20_000,
            verified_target_run_ids=(),
            unverified_target_run_ids=(),
            scan_complete=True,
            duration_seconds=0.01,
            probe_error=None,
        )
    )
    response = client.get("/api/v1/protection/targets")
    assert response.status_code == 200
    item = response.json()[0]
    assert item["evidence_status"] == "ok"
    assert item["observed_at"] is not None
    assert item["gap_reason"] == "not_scheduled"
