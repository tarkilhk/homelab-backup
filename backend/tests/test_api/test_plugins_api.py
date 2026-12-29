from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from app.core.plugins import loader
from app.plugins.invoiceninja.plugin import InvoiceNinjaPlugin


def test_profilarr_discovery_exposes_flat_mode_aware_schema(client: TestClient) -> None:
    plugins_response = client.get("/api/v1/plugins/")
    assert plugins_response.status_code == 200
    profilarr = next(item for item in plugins_response.json() if item["key"] == "profilarr")
    assert profilarr == {
        "key": "profilarr",
        "name": "profilarr",
        "version": "0.2.1",
        "restore_capability": "automatic",
    }

    schema_response = client.get("/api/v1/plugins/profilarr/schema")
    assert schema_response.status_code == 200
    schema = schema_response.json()
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["mode"]
    assert set(schema["properties"]) == {
        "mode",
        "database_path",
        "repository_path",
        "restore_directory",
    }
    assert schema["properties"]["mode"] == {
        "type": "string",
        "title": "Mode",
        "enum": ["source", "restore_destination"],
        "default": "source",
    }
    assert schema["properties"]["database_path"]["default"] == ("/sources/profilarr/profilarr.db")
    assert schema["properties"]["repository_path"]["default"] == ("/sources/profilarr/db")
    assert "default" not in schema["properties"]["restore_directory"]
    required_by_mode = {
        branch["if"]["properties"]["mode"]["const"]: branch["then"]["required"]
        for branch in schema["allOf"]
    }
    assert required_by_mode == {
        "source": ["database_path", "repository_path"],
        "restore_destination": ["restore_directory"],
    }


def test_invoice_ninja_public_discovery_schema_and_connectivity(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    secret = "invoice-api-test-token-must-not-escape"

    async def successful_probe(
        _self: InvoiceNinjaPlugin,
        config: dict[str, object],
    ) -> tuple[str, str]:
        assert config["token"] == secret
        return "Synthetic company", "Synthetic user"

    monkeypatch.setattr(InvoiceNinjaPlugin, "_probe", successful_probe)
    plugins_response = client.get("/api/v1/plugins/")
    assert plugins_response.status_code == 200
    entry = next(item for item in plugins_response.json() if item["key"] == "invoiceninja")
    assert entry["restore_capability"] == "partial"

    schema_response = client.get("/api/v1/plugins/invoiceninja/schema")
    assert schema_response.status_code == 200
    assert schema_response.json()["required"] == ["base_url", "token"]

    config = {"base_url": "https://invoice.local", "token": secret}
    path = tmp_path / "profiles.json"
    path.write_text(json.dumps({"billing": {"plugin_name": "invoiceninja", "config": config}}))
    monkeypatch.setenv("HB_PROFILES_FILE", str(path))
    profiles = client.get("/api/v1/plugins/profiles")
    assert profiles.status_code == 200
    assert profiles.json() == [{"profile_id": "billing", "plugin_name": "invoiceninja"}]
    ref = {"profile_id": "billing"}
    success = client.post("/api/v1/plugins/invoiceninja/test", json=ref)
    assert success.status_code == 200
    assert success.json() == {"ok": True}

    async def failed_probe(
        _self: InvoiceNinjaPlugin,
        _config: dict[str, object],
    ) -> tuple[str, str]:
        raise ConnectionError(f"Invoice Ninja rejected {secret}")

    monkeypatch.setattr(InvoiceNinjaPlugin, "_probe", failed_probe)
    failure = client.post("/api/v1/plugins/invoiceninja/test", json=ref)
    assert failure.status_code == 200
    assert failure.json() == {
        "ok": False,
        "error": "Cannot connect to the approved source",
    }
    assert secret not in failure.text


@pytest.mark.parametrize(
    ("exception", "message"),
    [
        (None, "Connection test failed"),
        (RuntimeError, "Connection test failed"),
        (ValueError, "Check the approved source configuration"),
        (FileNotFoundError, "Check the approved source configuration"),
        (PermissionError, "Source access denied"),
        (ConnectionError, "Cannot connect to the approved source"),
        (TimeoutError, "Connection timed out"),
    ],
)
def test_probes_only_publish_safe_diagnostics(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    exception: type[Exception] | None,
    message: str,
) -> None:
    probe = AsyncMock(
        return_value=False, side_effect=exception("private detail") if exception else None
    )
    monkeypatch.setattr(loader, "get_plugin", Mock(return_value=Mock(test=probe)))
    ref = {"profile_id": "test"}
    created = client.post("/api/v1/targets/", json={"name": "Test source", **ref})
    assert created.status_code == 201
    target_id = created.json()["id"]
    for response in (
        client.post("/api/v1/plugins/profilarr/test", json=ref),
        client.post(f"/api/v1/targets/{target_id}/test"),
    ):
        assert response.status_code == 200
        assert response.json() == {"ok": False, "error": message}
    assert probe.await_count == 2


def test_rejects_invalid_plugin_and_profile_overrides_before_loading_plugin(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    load = Mock()
    monkeypatch.setattr(loader, "get_plugin", load)
    ref = {"profile_id": "test"}
    for path, payload in (
        ("unknown/test", ref),
        ("invoiceninja/test", ref),
        ("profilarr/test", {"profile_id": "../test"}),
        ("profilarr/test", {"profile_id": "missing"}),
        ("profilarr/test", {"database_path": "private"}),
        ("profilarr/test", {**ref, "config": {"database_path": "private"}}),
        ("profilarr/test?database_path=private", ref),
    ):
        response = client.post(f"/api/v1/plugins/{path}", json=payload)
        assert response.status_code == 422
        assert "private" not in response.text
    load.assert_not_called()
