"""Public inputs must never become connection settings or secret-bearing output."""

import json

from app.models import Run, Target
from app.models.runs import TargetRun
from app.plugins.invoiceninja.plugin import InvoiceNinjaPlugin

MARKER = "test-secret-marker-3947"


def test_only_approved_profile_can_reach_plugin(
    client, monkeypatch, tmp_path, caplog, db_session_override
):
    path = tmp_path / "profiles.json"
    path.write_text(
        json.dumps(
            {
                "office": {
                    "plugin_name": "invoiceninja",
                    "config": {"base_url": "https://billing.invalid", "token": MARKER},
                },
                "privileged": {"plugin_name": "vaultwarden", "config": {}},
            }
        )
    )
    monkeypatch.setenv("HB_PROFILES_FILE", str(path))
    probes = []

    async def probe(self, config):
        probes.append(config)
        raise ConnectionError(MARKER)

    monkeypatch.setattr(InvoiceNinjaPlugin, "test", probe)
    assert client.get("/api/v1/plugins/profiles").json() == [
        {"profile_id": "office", "plugin_name": "invoiceninja"}
    ]
    url = "/api/v1/plugins/invoiceninja/test"
    for body in (
        {"profile_id": "missing"},
        {"profile_id": "privileged"},
        {"profile_id": "office", "base_url": MARKER},
        {"token": MARKER},
    ):
        response = client.post(url, json=body)
        assert response.status_code == 422
        assert MARKER not in response.text
    assert probes == []
    response = client.post("/api/v1/targets/", json={"name": "Billing", "profile_id": "office"})
    assert response.status_code == 201
    assert response.json()["configured"] is True
    assert "plugin_config_json" not in response.json()
    tid = response.json()["id"]
    endpoint = f"/api/v1/targets/{tid}"
    for method, dest in [(client.post, "/api/v1/targets/"), (client.put, endpoint)]:
        for body in (
            {"name": "invalid", "profile_id": "missing"},
            {"name": "invalid", "profile_id": "office", "plugin_config_json": MARKER},
        ):
            failed = method(dest, json=body)
            assert failed.status_code == 422 and MARKER not in failed.text
    target = db_session_override.get(Target, tid)
    assert target.name == "Billing"
    assert MARKER not in target.plugin_config_json
    for result in (
        client.post(url, json={"profile_id": "office"}),
        client.post(endpoint + "/test"),
    ):
        assert result.json()["ok"] is False
        assert MARKER not in result.text
    assert [p["token"] for p in probes] == [MARKER, MARKER]
    path.unlink()
    assert client.post(endpoint + "/test").status_code == 422
    assert len(probes) == 2
    assert MARKER not in caplog.text


def test_history_and_validation_never_echo_secrets(client, db_session_override):
    db = db_session_override
    target = Target(
        name="Example",
        slug="example",
        plugin_name="invoiceninja",
        plugin_config_json=json.dumps({"token": MARKER}),
    )
    run = Run(status="failed", message=MARKER, logs_text=MARKER)
    db.add_all([target, run])
    db.flush()
    db.add(
        TargetRun(
            run_id=run.id, target_id=target.id, status="failed", message=MARKER, logs_text=MARKER
        )
    )
    db.commit()
    for url in (
        "targets/",
        f"targets/{target.id}",
        "runs/",
        f"runs/{run.id}",
        "protection/targets",
    ):
        response = client.get("/api/v1/" + url)
        assert response.status_code == 200
        assert MARKER not in response.text
    invalid = client.post("/api/v1/targets/", json={"plugin_config_json": MARKER})
    assert invalid.status_code == 422 and MARKER not in invalid.text


def test_maintenance_diagnostics_are_private(client, db_session_override):
    from app.models import MaintenanceJob, MaintenanceRun

    db = db_session_override
    job = MaintenanceJob(
        name="Cleanup",
        key="nightly",
        job_type="retention_cleanup",
        schedule_cron="0 0 * * *",
        config_json=MARKER,
    )
    db.add(job)
    db.flush()
    run = MaintenanceRun(
        maintenance_job_id=job.id,
        status="failed",
        message=MARKER,
        result_json=json.dumps(
            {"error": MARKER, "suspension_reason": MARKER, "deleted_paths": [MARKER]}
        ),
    )
    db.add(run)
    db.commit()
    for url in ("jobs", f"jobs/{job.id}", "runs", f"runs/{run.id}"):
        response = client.get("/api/v1/maintenance/" + url)
        assert response.status_code == 200 and MARKER not in response.text


def test_direct_app_requires_verified_session(client, db_session_override):
    from app.models import Settings

    client.headers.clear()
    assert client.get("/health").status_code == 200
    assert client.get("/api/v1/targets/", headers={"X-HB-Role": "operator"}).status_code == 401
    assert client.get("/metrics").status_code == 401
    assert (
        client.post("/api/v1/targets/", json={"name": "Example", "profile_id": "test"}).status_code
        == 401
    )
    assert not db_session_override.query(Target).count()
    assert not db_session_override.query(Settings).count()


def test_viewer_reads_are_side_effect_free(client, db_session_override):
    from app.models import Settings

    client.headers["X-HB-Role"] = "viewer"
    from app.models import Tag, TargetTag

    db_session_override.add(Target(name="Unlinked", slug="unlinked"))
    db_session_override.commit()
    assert client.get("/api/v1/tags/").json() == []
    assert not db_session_override.query(Tag).count()
    assert not db_session_override.query(TargetTag).count()
    assert client.get("/api/v1/settings/").status_code == 200
    assert not db_session_override.query(Settings).count()
    assert (
        client.post("/api/v1/plugins/profilarr/test", json={"profile_id": "test"}).status_code
        == 403
    )
    assert client.post("/api/v1/settings/retention/run?confirmed=true").status_code == 403
