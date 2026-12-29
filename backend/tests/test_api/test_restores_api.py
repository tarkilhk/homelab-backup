"""The production web application must have no restore entry point."""

from importlib.util import find_spec

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import api, services
from app.main import app
from app.models import Run


def test_no_production_restore_endpoint(client: TestClient, db_session_override: Session) -> None:
    response = client.post(
        "/api/v1/restores/",
        json={"artifact_path": "/absent", "destination_target_id": 1, "isolated": True},
    )
    assert response.status_code == 404
    assert db_session_override.query(Run).count() == 0
    assert not any("restore" in path for path in app.openapi()["paths"])


def test_production_package_has_no_restore_dispatcher() -> None:
    assert not hasattr(api, "restores_router")
    assert not hasattr(services, "RestoreService")
    assert find_spec("app.api.restores") is None
    assert find_spec("app.services.restores") is None
