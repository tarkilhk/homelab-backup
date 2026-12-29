from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.plugins import loader
from app.models import Run, Target, TargetRun


def _create_target(client: TestClient, name: str) -> int:
    response = client.post("/api/v1/targets/", json={"name": name, "profile_id": "test"})
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


def test_targets_crud(client: TestClient, db_session_override: Session) -> None:
    response = client.post("/api/v1/targets/", json={"name": "Test Database", "profile_id": "test"})
    assert response.status_code == 201
    target = response.json()
    assert set(target) == {
        "id",
        "name",
        "slug",
        "plugin_name",
        "profile_id",
        "configured",
        "group_id",
        "created_at",
        "updated_at",
    }
    assert target["id"] > 0
    assert target["slug"] == "test-database"
    assert target["profile_id"] == "test"
    assert target["plugin_name"] == "profilarr"
    assert target["configured"] is True
    saved = db_session_override.get(Target, target["id"])
    assert saved is not None and saved.plugin_config_json
    assert json.loads(saved.plugin_config_json) == {"profile_id": "test"}

    url = f"/api/v1/targets/{target['id']}"
    assert client.get("/api/v1/targets/").json() == [target]
    assert client.get(url).json() == target
    renamed = client.put(url, json={"name": "Renamed Database"})
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Renamed Database"
    assert renamed.json()["profile_id"] == "test"
    assert "plugin_config_json" not in renamed.json()
    assert client.delete(url).status_code == 204
    assert client.get(url).status_code == 404
    assert client.get("/api/v1/targets/").json() == []
    assert client.post(url + "/test").status_code == 404
    archived = db_session_override.get(Target, target["id"])
    assert archived is not None
    assert archived.archived_at is not None


def test_only_valid_source_profiles_can_be_bound(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = {"mode": "source", "database_path": "/db.sqlite", "repository_path": "/db"}
    destination = {"mode": "restore_destination", "restore_directory": "/isolated"}
    invalid_profiles = [
        ("bazarr", {"mode": "source"}),
        ("bazarr", {"mode": "restore_destination"}),
        ("profilarr", {"mode": "source", "database_path": "/db.sqlite"}),
        ("profilarr", {**source, "database_path": ""}),
        ("profilarr", {**source, "legacy_path": "/private"}),
        ("profilarr", {"mode": "restore_destination"}),
        ("profilarr", destination),
        ("profilarr", {**destination, "database_path": "/db.sqlite"}),
        ("missing", source),
    ]
    path = tmp_path / "profiles.json"
    path.write_text(
        json.dumps(
            {
                f"source-{i}": {"plugin_name": plugin, "config": config}
                for i, (plugin, config) in enumerate(invalid_profiles)
            }
        )
    )
    monkeypatch.setenv("HB_PROFILES_FILE", str(path))
    for i in range(len(invalid_profiles)):
        response = client.post(
            "/api/v1/targets/", json={"name": f"Invalid {i}", "profile_id": f"source-{i}"}
        )
        assert response.status_code == 422
        assert "/private" not in response.text
    assert client.get("/api/v1/targets/").json() == []


def test_target_rebinds_to_approved_source_and_fails_closed_when_removed(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target_id = _create_target(client, "Test source")
    url = f"/api/v1/targets/{target_id}"
    path = tmp_path / "profiles.json"
    config = {"base_url": "https://billing.invalid", "token": "synthetic-secret"}
    path.write_text(json.dumps({"billing": {"plugin_name": "invoiceninja", "config": config}}))
    monkeypatch.setenv("HB_PROFILES_FILE", str(path))
    probe = AsyncMock(return_value=True)
    load = Mock(return_value=Mock(test=probe))
    monkeypatch.setattr(loader, "get_plugin", load)

    unbound = client.get(url).json()
    assert unbound["configured"] is False and unbound["profile_id"] is None
    assert client.post(url + "/test").status_code == 422
    load.assert_not_called()

    rebound = client.put(url, json={"profile_id": "billing"})
    assert rebound.status_code == 200
    assert rebound.json()["name"] == "Test source"
    assert rebound.json()["plugin_name"] == "invoiceninja"
    assert rebound.json()["profile_id"] == "billing"
    assert rebound.json()["configured"] is True
    assert "synthetic-secret" not in rebound.text
    assert client.post(url + "/test").json() == {"ok": True}
    load.assert_called_once_with("invoiceninja")
    probe.assert_awaited_once_with(config)

    path.write_text("{}")
    assert client.post(url + "/test").status_code == 422
    load.assert_called_once()


def test_saved_probe_refuses_caller_overrides_before_loading_plugin(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"/api/v1/targets/{_create_target(client, 'Source')}/test"
    load = Mock()
    monkeypatch.setattr(loader, "get_plugin", load)
    for response in (
        client.post(url, json={"profile_id": "test"}),
        client.post(url, json={"plugin_config_json": "private"}),
        client.post(url, content=b"{}"),
        client.post(url, params={"database_path": "private"}),
    ):
        assert response.status_code == 422
        assert "private" not in response.text
    load.assert_not_called()


def test_rejected_updates_leave_name_and_binding_intact(client: TestClient) -> None:
    url = f"/api/v1/targets/{_create_target(client, 'Source')}"
    original = client.get(url).json()
    for payload in (
        {},
        {"name": None},
        {"profile_id": None},
        {"name": "Changed", "profile_id": "missing"},
        {"plugin_name": "invoiceninja"},
        {"plugin_config_json": "{BAD JSON"},
    ):
        assert client.put(url, json=payload).status_code == 422
        assert client.get(url).json() == original


def test_targets_has_schedule_computed(client: TestClient) -> None:
    target_id = _create_target(client, "T1")

    # Initially no jobs -> schedules endpoint returns empty list
    r = client.get(f"/api/v1/targets/{target_id}/schedules")
    assert r.status_code == 200
    assert r.json() == []

    # Create a DIRECT tag attachment and a job for that tag
    r = client.post(f"/api/v1/targets/{target_id}/tags", json={"tag_names": ["backup"]})
    assert r.status_code == 200

    # Fetch created tag id via API (black-box test)
    r = client.get("/api/v1/tags/")
    assert r.status_code == 200
    tag_list = r.json()
    tag = next(t for t in tag_list if t["slug"] == "backup")

    # Create an enabled job for that tag
    r = client.post(
        "/api/v1/jobs/",
        json={
            "tag_id": tag["id"],
            "name": "Nightly",
            "schedule_cron": "* * * * *",
            "enabled": True,
        },
    )
    assert r.status_code == 201, r.text

    # List schedules via dedicated endpoint -> includes job name
    r = client.get(f"/api/v1/targets/{target_id}/schedules")
    assert r.status_code == 200
    assert r.json() == ["Nightly"]


def test_delete_target_with_history_archives_and_preserves_history_and_jobs(
    client: TestClient,
    db_session_override: Session,
) -> None:
    target_id = _create_target(client, "Protected DB")

    # Attach direct tag and create an enabled scheduled job on it
    r = client.post(f"/api/v1/targets/{target_id}/tags", json={"tag_names": ["backup"]})
    assert r.status_code == 200

    r = client.get("/api/v1/tags/")
    assert r.status_code == 200
    backup_tag_id = next(t["id"] for t in r.json() if t["slug"] == "backup")

    r = client.post(
        "/api/v1/jobs/",
        json={
            "tag_id": backup_tag_id,
            "name": "Nightly Protected",
            "schedule_cron": "0 2 * * *",
            "enabled": True,
        },
    )
    assert r.status_code == 201
    job_id = r.json()["id"]

    # Seed linked backup Run + TargetRun history
    run = Run(job_id=job_id, status="success", operation="backup")
    db_session_override.add(run)
    db_session_override.commit()
    db_session_override.refresh(run)

    target_run = TargetRun(
        run_id=run.id,
        target_id=target_id,
        status="success",
        operation="backup",
        artifact_path="/backups/protected-db/2026-01-01/dump.bin",
    )
    db_session_override.add(target_run)
    db_session_override.commit()
    db_session_override.refresh(target_run)

    # Deleting target with history archives it (204) instead of deleting or refusing
    r = client.delete(f"/api/v1/targets/{target_id}")
    assert r.status_code == 204

    # Target is hidden from active endpoints and rejects all target operations
    assert client.get(f"/api/v1/targets/{target_id}").status_code == 404
    assert all(t["id"] != target_id for t in client.get("/api/v1/targets/").json())
    assert client.put(f"/api/v1/targets/{target_id}", json={"name": "Nope"}).status_code == 404
    assert client.delete(f"/api/v1/targets/{target_id}").status_code == 404
    assert client.post(f"/api/v1/targets/{target_id}/test").status_code == 404
    assert client.get(f"/api/v1/targets/{target_id}/schedules").status_code == 404
    assert client.get(f"/api/v1/targets/{target_id}/tags").status_code == 404
    assert (
        client.post(f"/api/v1/targets/{target_id}/tags", json={"tag_names": ["x"]}).status_code
        == 404
    )
    assert (
        client.request(
            "DELETE", f"/api/v1/targets/{target_id}/tags", json={"tag_names": ["backup"]}
        ).status_code
        == 404
    )

    # Archived target is hidden from tag target listings; job remains intact and enabled
    r = client.get(f"/api/v1/tags/{backup_tag_id}/targets")
    assert r.status_code == 200
    assert r.json() == []

    r = client.get(f"/api/v1/jobs/{job_id}")
    assert r.status_code == 200
    assert r.json()["enabled"] is True

    # Historical run and target_run remain linked to the archived target
    r = client.get(f"/api/v1/runs/{run.id}")
    assert r.status_code == 200
    assert any(
        tr["id"] == target_run.id and tr["target_id"] == target_id for tr in r.json()["target_runs"]
    )

    persisted_target = db_session_override.get(Target, target_id)
    assert persisted_target is not None
    assert persisted_target.archived_at is not None
    persisted_tr = db_session_override.get(TargetRun, target_run.id)
    assert persisted_tr is not None
    assert persisted_tr.target_id == target_id


def test_delete_target_with_restore_only_history_archives_and_preserves_history(
    client: TestClient,
    db_session_override: Session,
) -> None:
    target_id = _create_target(client, "Restore Dest")

    # File-based restore history has job_id=None and links only via TargetRun.target_id
    run = Run(job_id=None, status="success", operation="restore")
    db_session_override.add(run)
    db_session_override.commit()
    db_session_override.refresh(run)

    target_run = TargetRun(
        run_id=run.id,
        target_id=target_id,
        status="success",
        operation="restore",
    )
    db_session_override.add(target_run)
    db_session_override.commit()
    db_session_override.refresh(target_run)

    r = client.delete(f"/api/v1/targets/{target_id}")
    assert r.status_code == 204

    assert client.get(f"/api/v1/targets/{target_id}").status_code == 404
    persisted_target = db_session_override.get(Target, target_id)
    assert persisted_target is not None
    assert persisted_target.archived_at is not None
    persisted_tr = db_session_override.get(TargetRun, target_run.id)
    assert persisted_tr is not None
    assert persisted_tr.target_id == target_id


def test_delete_target_without_history_archives_and_keeps_job_intact(
    client: TestClient,
    db_session_override: Session,
) -> None:
    target_id = _create_target(client, "Ephemeral Target")

    r = client.post(f"/api/v1/targets/{target_id}/tags", json={"tag_names": ["shared"]})
    assert r.status_code == 200

    r = client.get("/api/v1/tags/")
    assert r.status_code == 200
    shared_tag_id = next(t["id"] for t in r.json() if t["slug"] == "shared")

    r = client.post(
        "/api/v1/jobs/",
        json={
            "tag_id": shared_tag_id,
            "name": "Shared Job",
            "schedule_cron": "0 5 * * *",
            "enabled": True,
        },
    )
    assert r.status_code == 201
    job_id = r.json()["id"]

    # Target without history is also archived (204)
    r = client.delete(f"/api/v1/targets/{target_id}")
    assert r.status_code == 204

    r = client.get(f"/api/v1/targets/{target_id}")
    assert r.status_code == 404
    persisted_target = db_session_override.get(Target, target_id)
    assert persisted_target is not None
    assert persisted_target.archived_at is not None

    # Job remains intact and enabled
    r = client.get(f"/api/v1/jobs/{job_id}")
    assert r.status_code == 200
    assert r.json()["enabled"] is True

    # Unknown target still returns 404
    r = client.delete("/api/v1/targets/999999")
    assert r.status_code == 404
