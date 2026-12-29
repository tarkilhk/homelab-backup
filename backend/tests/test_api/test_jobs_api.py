from __future__ import annotations

import tempfile
import time
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.plugins.base import BackupContext, BackupPlugin, RestoreContext
from app.core.plugins.sidecar import write_backup_sidecar
from app.models import Job as JobModel
from app.models import Run as RunModel
from app.models import Tag as TagModel
from app.models import TargetRun as TargetRunModel
from app.services import TargetService


def wait_for_run_completion(
    client: TestClient,
    run_id: int,
    *,
    timeout_sec: float = 2.0,
    interval_sec: float = 0.05,
) -> Dict[str, Any]:
    """Poll the run until it leaves the running state or timeout."""
    deadline = time.monotonic() + timeout_sec
    last_payload: Dict[str, Any] | None = None
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/runs/{run_id}")
        if r.status_code == 200:
            payload = r.json()
            last_payload = payload
            if payload.get("status") != "running":
                return payload
        time.sleep(interval_sec)
    raise AssertionError(f"Run {run_id} did not complete. Last payload={last_payload}")


def test_jobs_crud_and_run_now(
    inline_capture, tmp_path, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Provide a minimal success plugin so the run-now path can complete
    class _SuccessPlugin(BackupPlugin):
        async def validate_config(self, config: Dict[str, Any]) -> bool:  # noqa: ARG002
            return True

        async def test(self, config: Dict[str, Any]) -> bool:  # noqa: ARG002
            return True

        async def backup(self, context: BackupContext) -> Dict[str, Any]:  # noqa: ARG002
            with tempfile.NamedTemporaryFile(
                dir=tmp_path, prefix="backup-test-", suffix=".txt", delete=False
            ) as artifact:
                artifact.write(b"test backup")
                path = artifact.name
            write_backup_sidecar(path, self, context)
            return {"artifact_path": path}

        async def restore(self, context: RestoreContext) -> Dict[str, Any]:  # noqa: ARG002
            return {"ok": True}

        async def get_status(self, context: BackupContext) -> Dict[str, Any]:  # noqa: ARG002
            return {"ok": True}

    monkeypatch.setattr("app.core.capture.get_plugin", lambda name: _SuccessPlugin(name))
    # Need a target first (auto-tag should be created for target name)
    target_payload = {
        "name": "Test Service",
        "profile_id": "test",
    }
    r = client.post("/api/v1/targets/", json=target_payload)
    assert r.status_code == 201
    target_id = r.json()["id"]

    # Resolve auto-tag id for this target via Tags API
    r = client.get("/api/v1/tags/")
    assert r.status_code == 200
    tags = r.json()
    tag_id = next(t["id"] for t in tags if t.get("display_name") == "Test Service")

    # Create job by tag
    job_payload = {
        "tag_id": tag_id,
        "name": "Daily Backup",
        "schedule_cron": "0 2 * * *",
        "enabled": True,
    }
    r = client.post("/api/v1/jobs/", json=job_payload)
    assert r.status_code == 201, r.text
    job = r.json()
    job_id = job["id"]

    # List jobs
    r = client.get("/api/v1/jobs/")
    assert r.status_code == 200
    assert any(item["id"] == job_id for item in r.json())

    # Get by id
    r = client.get(f"/api/v1/jobs/{job_id}")
    assert r.status_code == 200
    assert r.json()["id"] == job_id

    # Update
    r = client.put(f"/api/v1/jobs/{job_id}", json={"name": "Nightly Backup"})
    assert r.status_code == 200
    assert r.json()["name"] == "Nightly Backup"

    # Trigger run now (dummy, async)
    r = client.post(f"/api/v1/jobs/{job_id}/run")
    assert r.status_code == 200
    run = r.json()
    assert run["job_id"] == job_id
    assert run["status"] in {"running", "success"}
    assert run["started_at"] is not None
    run_id = run["id"]
    run = wait_for_run_completion(client, run_id) if run["status"] == "running" else run
    assert run["status"] == "success"
    assert run["finished_at"] is not None

    # Runs listing should include it
    r = client.get("/api/v1/runs/")
    assert r.status_code == 200
    assert any(item["id"] == run_id for item in r.json())

    # Runs get by id
    r = client.get(f"/api/v1/runs/{run_id}")
    assert r.status_code == 200
    assert r.json()["id"] == run_id

    # Deleting a job with linked run history archives it (204) while preserving history
    r = client.delete(f"/api/v1/jobs/{job_id}")
    assert r.status_code == 204

    # Job is hidden from active endpoints and rejects further operations
    assert client.get(f"/api/v1/jobs/{job_id}").status_code == 404
    assert all(item["id"] != job_id for item in client.get("/api/v1/jobs/").json())
    assert client.put(f"/api/v1/jobs/{job_id}", json={"name": "Archived Edit"}).status_code == 404
    assert client.delete(f"/api/v1/jobs/{job_id}").status_code == 404
    assert client.post(f"/api/v1/jobs/{job_id}/run").status_code == 404

    # Historical run ownership and display fields remain intact
    r = client.get(f"/api/v1/runs/{run_id}")
    assert r.status_code == 200
    assert r.json()["job_id"] == job_id
    assert r.json()["display_job_name"] == "Nightly Backup"

    # Archived job is no longer an active schedule on the target
    r = client.get(f"/api/v1/targets/{target_id}/schedules")
    assert r.status_code == 200
    assert r.json() == []

    # Deleting a job without history also archives it (204)
    r = client.post(
        "/api/v1/jobs/",
        json={
            "tag_id": tag_id,
            "name": "Unused Job",
            "schedule_cron": "0 4 * * *",
            "enabled": True,
        },
    )
    assert r.status_code == 201
    clean_job_id = r.json()["id"]

    r = client.delete(f"/api/v1/jobs/{clean_job_id}")
    assert r.status_code == 204

    # 404 after archive
    r = client.get(f"/api/v1/jobs/{clean_job_id}")
    assert r.status_code == 404


def test_failure_triggers_email_notifier(
    inline_capture, client: TestClient, monkeypatch: object
) -> None:
    # Create target and job
    r = client.post(
        "/api/v1/targets/",
        json={"name": "Svc2", "profile_id": "test"},
    )
    assert r.status_code == 201
    target = r.json()
    # Resolve auto-tag id for this target
    r = client.get("/api/v1/tags/")
    assert r.status_code == 200
    tags = r.json()
    tag_id = next(t["id"] for t in tags if t.get("display_name") == target["name"])

    r = client.post(
        "/api/v1/jobs/",
        json={
            "tag_id": tag_id,
            "name": "Will Fail",
            "schedule_cron": "0 3 * * *",
            "enabled": True,
        },
    )
    assert r.status_code == 201
    job_id = r.json()["id"]

    # Monkeypatch scheduler to use a plugin that raises
    class _FailingPlugin:
        def __init__(self, name: str) -> None:
            self.name = name

        async def backup(self, ctx):  # type: ignore[no-untyped-def]
            raise RuntimeError("boom")

    import app.core.scheduler as sched

    monkeypatch.setattr("app.core.capture.get_plugin", lambda name: _FailingPlugin(name))

    sent = {"called": 0}

    def _fake_send(subj: str, body: str) -> None:  # noqa: ARG001
        sent["called"] += 1

    monkeypatch.setattr(sched, "send_failure_email", _fake_send)

    # Trigger run now -> should fail and call notifier
    r = client.post(f"/api/v1/jobs/{job_id}/run")
    assert r.status_code == 200
    payload = r.json()
    assert payload["status"] in {"running", "failed"}
    run = (
        wait_for_run_completion(client, payload["id"])
        if payload["status"] == "running"
        else payload
    )
    assert run["status"] == "failed"
    assert sent["called"] == 1


def test_delete_job_safeguards_with_and_without_history(
    client: TestClient,
    db_session_override: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    removed_job_ids: list[int] = []
    monkeypatch.setattr(
        "app.core.scheduler.remove_job",
        lambda job_id: removed_job_ids.append(job_id) or True,
    )

    # Seed target via service so this safeguard test exercises the Jobs API
    # independently of TargetCreate schema changes
    target = TargetService(db_session_override).create(
        name="History Target",
        profile_id="test",
    )
    target_id = target.id

    r = client.get("/api/v1/tags/")
    assert r.status_code == 200
    tag_id = next(t["id"] for t in r.json() if t["display_name"] == "History Target")

    # Create two enabled jobs on the target's tag
    r = client.post(
        "/api/v1/jobs/",
        json={
            "tag_id": tag_id,
            "name": "Job With History",
            "schedule_cron": "0 2 * * *",
            "enabled": True,
        },
    )
    assert r.status_code == 201
    job_with_history_id = r.json()["id"]

    r = client.post(
        "/api/v1/jobs/",
        json={
            "tag_id": tag_id,
            "name": "Job Without History",
            "schedule_cron": "0 3 * * *",
            "enabled": True,
        },
    )
    assert r.status_code == 201
    job_without_history_id = r.json()["id"]

    # Seed linked run + target_run history for the first job
    run = RunModel(job_id=job_with_history_id, status="success", operation="backup")
    db_session_override.add(run)
    db_session_override.commit()
    db_session_override.refresh(run)

    target_run = TargetRunModel(
        run_id=run.id,
        target_id=target_id,
        status="success",
        operation="backup",
        artifact_path="/backups/history-target/2026-01-01/dump.bin",
    )
    db_session_override.add(target_run)
    db_session_override.commit()
    db_session_override.refresh(target_run)

    # Deleting job WITH history archives it (204), removes from scheduler, and preserves history
    r = client.delete(f"/api/v1/jobs/{job_with_history_id}")
    assert r.status_code == 204
    assert removed_job_ids == [job_with_history_id]

    assert client.get(f"/api/v1/jobs/{job_with_history_id}").status_code == 404
    assert all(item["id"] != job_with_history_id for item in client.get("/api/v1/jobs/").json())
    assert (
        client.put(f"/api/v1/jobs/{job_with_history_id}", json={"enabled": True}).status_code == 404
    )
    assert client.post(f"/api/v1/jobs/{job_with_history_id}/run").status_code == 404
    assert client.delete(f"/api/v1/jobs/{job_with_history_id}").status_code == 404

    persisted_with_history = db_session_override.get(JobModel, job_with_history_id)
    assert persisted_with_history is not None
    assert persisted_with_history.archived_at is not None
    assert persisted_with_history.enabled is False

    r = client.get(f"/api/v1/runs/{run.id}")
    assert r.status_code == 200
    assert r.json()["job_id"] == job_with_history_id
    assert any(
        tr["id"] == target_run.id and tr["target_id"] == target_id for tr in r.json()["target_runs"]
    )

    r = client.get(f"/api/v1/targets/{target_id}/schedules")
    assert r.status_code == 200
    assert r.json() == ["Job Without History"]

    r = client.get("/api/v1/jobs/upcoming")
    assert r.status_code == 200
    upcoming_ids = [item["job_id"] for item in r.json()]
    assert job_with_history_id not in upcoming_ids
    assert job_without_history_id in upcoming_ids

    # No archive sentinel tag/job created
    assert db_session_override.query(TagModel).filter(TagModel.slug == "archived").first() is None
    assert db_session_override.query(JobModel).filter(JobModel.name == "N/A").first() is None

    # Deleting job WITHOUT history also archives (204), removes from scheduler, creates no sentinel
    r = client.delete(f"/api/v1/jobs/{job_without_history_id}")
    assert r.status_code == 204
    assert removed_job_ids == [job_with_history_id, job_without_history_id]

    r = client.get(f"/api/v1/jobs/{job_without_history_id}")
    assert r.status_code == 404
    persisted_without_history = db_session_override.get(JobModel, job_without_history_id)
    assert persisted_without_history is not None
    assert persisted_without_history.archived_at is not None
    assert persisted_without_history.enabled is False

    r = client.get(f"/api/v1/targets/{target_id}/schedules")
    assert r.status_code == 200
    assert r.json() == []

    assert db_session_override.query(TagModel).filter(TagModel.slug == "archived").first() is None
    assert db_session_override.query(JobModel).filter(JobModel.name == "N/A").first() is None

    # Deleting unknown job still returns 404
    r = client.delete("/api/v1/jobs/999999")
    assert r.status_code == 404
