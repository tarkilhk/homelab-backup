from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Run, TargetRun
from app.services import TargetService


def test_targets_crud(client: TestClient) -> None:
    # Create
    create_payload = {
        "name": "Test Database",
        "plugin_name": "dummy",
        "plugin_config_json": "{}",
    }
    r = client.post("/api/v1/targets/", json=create_payload)
    assert r.status_code == 201, r.text
    target = r.json()
    assert target["id"] > 0
    assert target["slug"] == "test-database"

    target_id = target["id"]

    # List
    r = client.get("/api/v1/targets/")
    assert r.status_code == 200
    items = r.json()
    assert isinstance(items, list)
    assert any(item["id"] == target_id for item in items)

    # Get by id
    r = client.get(f"/api/v1/targets/{target_id}")
    assert r.status_code == 200
    assert r.json()["id"] == target_id

    # Update
    r = client.put(f"/api/v1/targets/{target_id}", json={"name": "Renamed Database"})
    assert r.status_code == 200
    assert r.json()["name"] == "Renamed Database"

    # Delete
    r = client.delete(f"/api/v1/targets/{target_id}")
    assert r.status_code == 204

    # 404 after delete
    r = client.get(f"/api/v1/targets/{target_id}")
    assert r.status_code == 404


def test_bazarr_target_persistence_enforces_mode_specific_required_fields(
    client: TestClient,
) -> None:
    for name, config in (
        ("Incomplete Bazarr source", {"mode": "source"}),
        ("Incomplete Bazarr restore", {"mode": "restore_destination"}),
    ):
        response = client.post(
            "/api/v1/targets/",
            json={
                "name": name,
                "plugin_name": "bazarr",
                "plugin_config_json": json.dumps(config),
            },
        )
        assert response.status_code == 422
        assert "required property" in response.json()["detail"]


def test_profilarr_target_persistence_is_exact_and_mode_aware(
    client: TestClient,
) -> None:
    configurations = (
        (
            "Profilarr source",
            {
                "mode": "source",
                "database_path": "/sources/profilarr/profilarr.db",
                "repository_path": "/sources/profilarr/db",
            },
        ),
        (
            "Profilarr restore destination",
            {
                "mode": "restore_destination",
                "restore_directory": "/tmp/profilarr-drill/config",
            },
        ),
    )
    for name, config in configurations:
        serialized = json.dumps(config, sort_keys=True)
        response = client.post(
            "/api/v1/targets/",
            json={
                "name": name,
                "plugin_name": "profilarr",
                "plugin_config_json": serialized,
            },
        )
        assert response.status_code == 201, response.text
        assert response.json()["plugin_name"] == "profilarr"
        assert response.json()["plugin_config_json"] == serialized

    invalid_configurations = (
        {"mode": "source", "database_path": "/sources/profilarr/profilarr.db"},
        {"mode": "restore_destination"},
        {
            "mode": "source",
            "database_path": "",
            "repository_path": "/sources/profilarr/db",
        },
        {
            "mode": "restore_destination",
            "restore_directory": "/tmp/profilarr-drill/config",
            "database_path": "/sources/profilarr/profilarr.db",
        },
        {
            "mode": "source",
            "database_path": "/sources/profilarr/profilarr.db",
            "repository_path": "/sources/profilarr/db",
            "legacy_path": "/config",
        },
    )
    for index, config in enumerate(invalid_configurations):
        response = client.post(
            "/api/v1/targets/",
            json={
                "name": f"Invalid Profilarr {index}",
                "plugin_name": "profilarr",
                "plugin_config_json": json.dumps(config),
            },
        )
        assert response.status_code == 422


def test_targets_test_endpoint(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Create a target
    r = client.post(
        "/api/v1/targets/",
        json={"name": "T1", "plugin_name": "dummy", "plugin_config_json": '{"a":1}'},
    )
    assert r.status_code == 201
    tid = r.json()["id"]

    # Monkeypatch endpoint-local get_plugin
    from app.core.plugins import loader as plugins_loader

    class _DummyPlugin:
        def __init__(self, name: str) -> None:
            self.name = name

        async def test(self, cfg):  # type: ignore[no-untyped-def]
            return cfg.get("a") == 1

    monkeypatch.setattr(plugins_loader, "get_plugin", lambda key: _DummyPlugin(key))

    # ok true
    r = client.post(f"/api/v1/targets/{tid}/test")
    assert r.status_code == 200
    assert r.json()["ok"] is True

    # Update target to make test false - API provides default error message
    r = client.put(f"/api/v1/targets/{tid}", json={"plugin_config_json": '{"a":2}'})
    assert r.status_code == 200

    r = client.post(f"/api/v1/targets/{tid}/test")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["error"] == "Connection test failed"

    # Invalid JSON -> 400
    r = client.put(f"/api/v1/targets/{tid}", json={"plugin_config_json": "{BAD JSON"})
    assert r.status_code == 200
    r = client.post(f"/api/v1/targets/{tid}/test")
    assert r.status_code == 400

    # Raises ValueError -> ok false + specific error message
    class _ValueErrorPlugin:
        def __init__(self, name: str) -> None:
            self.name = name

        async def test(self, cfg):  # type: ignore[no-untyped-def]
            raise ValueError("Invalid configuration: base_url and api_key are required")

    r = client.put(
        f"/api/v1/targets/{tid}", json={"plugin_name": "vaultwarden", "plugin_config_json": "{}"}
    )
    assert r.status_code == 200
    monkeypatch.setattr(plugins_loader, "get_plugin", lambda key: _ValueErrorPlugin(key))
    r = client.post(f"/api/v1/targets/{tid}/test")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["error"] == "Invalid configuration: base_url and api_key are required"

    # Raises FileNotFoundError -> ok false + specific error message
    class _FileNotFoundPlugin:
        def __init__(self, name: str) -> None:
            self.name = name

        async def test(self, cfg):  # type: ignore[no-untyped-def]
            raise FileNotFoundError("Container 'xyz' not found")

    monkeypatch.setattr(plugins_loader, "get_plugin", lambda key: _FileNotFoundPlugin(key))
    r = client.post(f"/api/v1/targets/{tid}/test")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["error"] == "Container 'xyz' not found"

    # Raises ConnectionError -> ok false + specific error message
    class _ConnectionErrorPlugin:
        def __init__(self, name: str) -> None:
            self.name = name

        async def test(self, cfg):  # type: ignore[no-untyped-def]
            raise ConnectionError("Failed to connect to server: connection refused")

    monkeypatch.setattr(plugins_loader, "get_plugin", lambda key: _ConnectionErrorPlugin(key))
    r = client.post(f"/api/v1/targets/{tid}/test")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["error"] == "Failed to connect to server: connection refused"

    # Unknown plugin on target -> 404
    r = client.put(f"/api/v1/targets/{tid}", json={"plugin_name": "missing"})
    assert r.status_code == 200
    monkeypatch.setattr(
        plugins_loader, "get_plugin", lambda key: (_ for _ in ()).throw(KeyError("nope"))
    )
    r = client.post(f"/api/v1/targets/{tid}/test")
    assert r.status_code == 404


def test_targets_has_schedule_computed(client: TestClient) -> None:
    # Create a target T1
    r = client.post(
        "/api/v1/targets/",
        json={"name": "T1", "plugin_name": "dummy", "plugin_config_json": "{}"},
    )
    assert r.status_code == 201
    t1 = r.json()

    # Initially no jobs -> schedules endpoint returns empty list
    r = client.get(f"/api/v1/targets/{t1['id']}/schedules")
    assert r.status_code == 200
    assert r.json() == []

    # Create a DIRECT tag attachment and a job for that tag
    r = client.post("/api/v1/targets/%d/tags" % t1["id"], json={"tag_names": ["backup"]})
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
    r = client.get(f"/api/v1/targets/{t1['id']}/schedules")
    assert r.status_code == 200
    assert r.json() == ["Nightly"]


def test_delete_target_with_history_returns_409_and_preserves_schedule_ownership(
    client: TestClient,
    db_session_override: Session,
) -> None:
    target = TargetService(db_session_override).create(
        name="Protected DB",
        plugin_name="dummy",
        plugin_config_json="{}",
    )
    target_id = target.id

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

    # Deleting target with history must return 409
    r = client.delete(f"/api/v1/targets/{target_id}")
    assert r.status_code == 409
    assert "history" in r.json()["detail"].lower()

    # Target, history, tags, and schedule ownership remain completely unchanged
    r = client.get(f"/api/v1/targets/{target_id}")
    assert r.status_code == 200
    assert r.json()["id"] == target_id

    r = client.get(f"/api/v1/targets/{target_id}/schedules")
    assert r.status_code == 200
    assert r.json() == ["Nightly Protected"]

    r = client.get(f"/api/v1/targets/{target_id}/tags")
    assert r.status_code == 200
    origins = {(entry["tag"]["slug"], entry["origin"]) for entry in r.json()}
    assert ("protected-db", "AUTO") in origins
    assert ("backup", "DIRECT") in origins

    r = client.get(f"/api/v1/runs/{run.id}")
    assert r.status_code == 200
    assert any(tr["id"] == target_run.id and tr["target_id"] == target_id for tr in r.json()["target_runs"])

    persisted_tr = db_session_override.get(TargetRun, target_run.id)
    assert persisted_tr is not None
    assert persisted_tr.target_id == target_id


def test_delete_target_with_restore_only_history_returns_409(
    client: TestClient,
    db_session_override: Session,
) -> None:
    target = TargetService(db_session_override).create(
        name="Restore Dest",
        plugin_name="dummy",
        plugin_config_json="{}",
    )
    target_id = target.id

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
    assert r.status_code == 409
    assert "history" in r.json()["detail"].lower()

    r = client.get(f"/api/v1/targets/{target_id}")
    assert r.status_code == 200
    assert db_session_override.get(TargetRun, target_run.id) is not None


def test_delete_target_without_history_succeeds_and_keeps_job_intact(
    client: TestClient,
    db_session_override: Session,
) -> None:
    target = TargetService(db_session_override).create(
        name="Ephemeral Target",
        plugin_name="dummy",
        plugin_config_json="{}",
    )
    target_id = target.id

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

    # Target has a schedule but NO linked history -> removal succeeds (204)
    r = client.delete(f"/api/v1/targets/{target_id}")
    assert r.status_code == 204

    r = client.get(f"/api/v1/targets/{target_id}")
    assert r.status_code == 404

    # Job remains intact and enabled
    r = client.get(f"/api/v1/jobs/{job_id}")
    assert r.status_code == 200
    assert r.json()["enabled"] is True

    # Unknown target still returns 404
    r = client.delete("/api/v1/targets/999999")
    assert r.status_code == 404
