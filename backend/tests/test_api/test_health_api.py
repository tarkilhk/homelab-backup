"""Focused tests for /health liveness and /ready DB readiness independent of storage."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.services import storage


def test_health_and_ready_are_public_and_storage_failure_does_not_break_readiness(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    monkeypatch.setattr(storage, "STATE_DIR", state_dir)

    # Ensure neither /health nor /ready touches /backups
    monkeypatch.setattr(
        storage,
        "repository_root",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("probe touched storage")),
    )

    client.headers.clear()
    assert client.get("/health").status_code == 200
    assert client.get("/health").json() == {"status": "ok"}

    # Never observed storage -> DB is still ready (HTTP 200), storage reported unavailable
    ready_resp = client.get("/ready")
    assert ready_resp.status_code == 200
    body = ready_resp.json()
    assert body["status"] == "ready"
    assert body["database"] == "ok"
    assert body["storage"]["status"] == "never_observed"
    assert body["storage"]["identity_ok"] is False
    assert body["storage"]["fresh"] is False

    # Absent, wrong, read-only, full, timeout storage all keep /ready HTTP 200
    now = datetime.now(timezone.utc)
    for status_name, id_ok, writable in [
        ("absent", False, False),
        ("wrong", False, False),
        ("read_only", True, False),
        ("full", True, False),
        ("timeout", False, False),
    ]:
        storage.save_observation(
            storage.RepositoryObservation(
                observed_at=now,
                heartbeat_at=now,
                status=status_name,
                repository_identity_ok=id_ok,
                writable=writable,
                empty=False,
                free_bytes=0 if status_name == "full" else None,
                total_bytes=1024 if status_name == "full" else None,
                verified_target_run_ids=(),
                unverified_target_run_ids=(),
                scan_complete=status_name in {"read_only", "full"},
                duration_seconds=0.05,
                probe_error=status_name,
            )
        )
        resp = client.get("/ready")
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["status"] == "ready"
        assert payload["database"] == "ok"
        assert payload["storage"]["status"] == status_name
        assert payload["storage"]["identity_ok"] is id_ok
        assert payload["storage"]["writable"] is writable
        assert payload["storage"]["fresh"] is True

    # Stale observation reported as stale while DB remains ready
    old = now - timedelta(hours=2)
    storage.save_observation(
        storage.RepositoryObservation(
            observed_at=old,
            heartbeat_at=old,
            status="ok",
            repository_identity_ok=True,
            writable=True,
            empty=False,
            free_bytes=10_000,
            total_bytes=20_000,
            verified_target_run_ids=(),
            unverified_target_run_ids=(),
            scan_complete=True,
            duration_seconds=0.05,
            probe_error=None,
        )
    )
    stale_resp = client.get("/ready")
    assert stale_resp.status_code == 200
    assert stale_resp.json()["storage"]["status"] == "stale"
    assert stale_resp.json()["storage"]["fresh"] is False


def test_ready_returns_503_when_database_is_unavailable_even_if_storage_is_ok(
    client: TestClient, db_session_override, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage, "STATE_DIR", tmp_path / "state")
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

    def broken_execute(*_args, **_kwargs):
        raise OperationalError("SELECT 1", {}, Exception("db down"))

    monkeypatch.setattr(db_session_override, "execute", broken_execute)

    client.headers.clear()
    # Process liveness still 200
    assert client.get("/health").status_code == 200
    # DB readiness returns 503 without leaking raw DB errors
    resp = client.get("/ready")
    assert resp.status_code == 503
    assert resp.json()["status"] == "not_ready"
    assert resp.json()["database"] == "unavailable"
    assert "db down" not in resp.text
