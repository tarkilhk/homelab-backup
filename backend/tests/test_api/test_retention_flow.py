import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.models import Job, Run, Tag, Target, TargetRun, TargetTag


def test_authenticated_preview_and_apply_use_real_repository(
    client, db_session_override, tmp_path, monkeypatch
):
    from app.models import MaintenanceJob
    from app.services import storage

    db = db_session_override
    marker = tmp_path / ".hb-repository-id"
    marker.write_text("lab")
    monkeypatch.setattr(storage, "REPOSITORY_ROOT", tmp_path)
    monkeypatch.setenv("HB_REPOSITORY_ID", "lab")
    now = datetime.now(timezone.utc)
    target = Target(
        name="Lab", slug="lab", plugin_name="profilarr", plugin_config_json='{"profile_id":"test"}'
    )
    tag = Tag(display_name="Daily")
    db.add_all(
        [
            target,
            tag,
            MaintenanceJob(
                key="retention_cleanup_manual",
                job_type="retention_cleanup",
                name="Manual",
                schedule_cron="0 0 1 1 *",
            ),
        ]
    )
    db.flush()
    job = Job(
        tag_id=tag.id,
        name="Daily",
        schedule_cron="0 0 1 1 *",
        retention_policy_json='{"rules":[{"unit":"day","window":1}]}',
    )
    db.add_all([job, TargetTag(tag_id=tag.id, target_id=target.id, origin="DIRECT")])
    db.flush()
    files = []
    for age in (0, 5, 8):
        when = now - timedelta(days=age)
        run = Run(job_id=job.id, status="success", started_at=when, finished_at=when)
        db.add(run)
        db.flush()
        file = tmp_path / "lab" / when.date().isoformat() / "file"
        file.parent.mkdir(parents=True)
        data = f"generation {age}".encode()
        file.write_bytes(data)
        meta = dict(
            artifact_bytes=len(data),
            artifact_path=str(file),
            sha256=hashlib.sha256(data).hexdigest(),
        )
        Path(str(file) + ".meta.json").write_text(
            json.dumps({**meta, "plugin_name": "profilarr", "target_slug": "lab"})
        )
        db.add(
            TargetRun(
                **meta,
                status="success",
                run_id=run.id,
                target_id=target.id,
                started_at=when,
                finished_at=when,
                generation_id=str(age),
                source_identity_json=target.plugin_config_json,
            )
        )
        files.append(file)
    db.commit()
    api = "/api/v1/settings/retention/"
    result = client.post(api + "preview").json()
    assert result["delete_count"] == 1
    body = {"preview_id": result["preview_id"]}
    assert client.post(api + "run", json=body, headers={"X-HB-Role": "viewer"}).status_code == 403
    marker.write_text("unexpected")
    assert client.post(api + "run", json=body).status_code == 409
    assert all(f.exists() for f in files)
    marker.write_text("lab")
    body = {"preview_id": client.post(api + "preview").json()["preview_id"]}
    result = client.post(api + "run", json=body)
    assert result.status_code == 200 and result.json()["delete_count"] == 1
    assert [f.exists() for f in files] == [True, True, False]
    assert db.query(TargetRun).count() == 3
