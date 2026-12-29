from __future__ import annotations

from fastapi.testclient import TestClient


def test_tags_api_hides_archived_targets_and_preserves_archived_job_tags(
    client: TestClient,
) -> None:
    # A normal tag named "Archived" is no longer hidden by the legacy sentinel filter
    r = client.post("/api/v1/tags/", json={"name": "Archived"})
    assert r.status_code == 201
    archived_tag_id = r.json()["id"]
    assert client.get(f"/api/v1/tags/{archived_tag_id}").status_code == 200
    assert any(t["id"] == archived_tag_id for t in client.get("/api/v1/tags/").json())

    # Create two targets and attach both to a shared tag
    r = client.post("/api/v1/targets/", json={"name": "ActiveOne", "profile_id": "test"})
    assert r.status_code == 201
    active_id = r.json()["id"]

    r = client.post("/api/v1/targets/", json={"name": "ArchivedOne", "profile_id": "test"})
    assert r.status_code == 201
    archived_id = r.json()["id"]

    assert (
        client.post(f"/api/v1/targets/{active_id}/tags", json={"tag_names": ["shared"]}).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/targets/{archived_id}/tags", json={"tag_names": ["shared"]}
        ).status_code
        == 200
    )

    shared_tag_id = next(
        t["id"] for t in client.get("/api/v1/tags/").json() if t["slug"] == "shared"
    )

    # Archive one target -> hidden from GET /tags/{tag_id}/targets
    assert client.delete(f"/api/v1/targets/{archived_id}").status_code == 204
    r = client.get(f"/api/v1/tags/{shared_tag_id}/targets")
    assert r.status_code == 200
    assert [entry["target"]["id"] for entry in r.json()] == [active_id]

    # Create and archive a job on the shared tag -> tag deletion still returns 409
    r = client.post(
        "/api/v1/jobs/",
        json={
            "tag_id": shared_tag_id,
            "name": "Shared Job",
            "schedule_cron": "0 2 * * *",
            "enabled": True,
        },
    )
    assert r.status_code == 201
    job_id = r.json()["id"]
    assert client.delete(f"/api/v1/jobs/{job_id}").status_code == 204

    assert client.delete(f"/api/v1/tags/{shared_tag_id}").status_code == 409
