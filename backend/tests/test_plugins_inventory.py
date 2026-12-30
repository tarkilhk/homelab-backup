"""Verify all 21 preserved backup plugins and confirm legacy web routes are retired."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.plugins import loader
from app.main import app

EXPECTED_21_PLUGINS = {
    "audiobookshelf",
    "bazarr",
    "calcom",
    "gitea",
    "hindsight",
    "homelab_backup",
    "invoiceninja",
    "jellyfin",
    "lidarr",
    "mysql",
    "pihole",
    "postgresql",
    "profilarr",
    "prowlarr",
    "radarr",
    "readarr",
    "sftpgo",
    "sonarr",
    "termix",
    "vaultwarden",
    "wordpress",
}


def test_all_21_plugins_discoverable_with_valid_schemas_and_restore_capability() -> None:
    discovered = {item["key"] for item in loader.list_plugins()}
    assert EXPECTED_21_PLUGINS.issubset(discovered)
    for key in sorted(EXPECTED_21_PLUGINS):
        plugin = loader.get_plugin(key)
        assert plugin.restore_capability in {"automatic", "partial", "manual"}
        schema_path = loader.get_plugin_schema_path(key)
        assert schema_path is not None and Path(schema_path).is_file()
        schema = json.loads(Path(schema_path).read_text(encoding="utf-8"))
        assert isinstance(schema, dict) and schema.get("type") == "object"


def test_unified_app_retires_legacy_routes_and_keeps_health() -> None:
    paths = {getattr(route, "path", "") for route in app.routes}
    # Active Plan 026 routes
    assert "/health" in paths
    assert "/ready" in paths
    assert "/api/v1/session" in paths
    assert "/api/v1/worker/sync" in paths
    assert "/api/v1/services" in paths
    assert "/api/v1/services/{service_id}" in paths
    assert "/api/v1/services/{service_id}/backup" in paths
    assert "/api/v1/services/{service_id}/probe" in paths
    assert "/api/v1/services/{service_id}/archive" in paths
    assert "/api/v1/activity" in paths
    assert "/api/v1/settings" in paths

    # Retired legacy routes must NOT exist (no compatibility shims, no web restore, no retention cleanup)
    for retired in (
        "/api/v1/targets/",
        "/api/v1/jobs/",
        "/api/v1/groups/",
        "/api/v1/tags/",
        "/api/v1/runs/",
        "/api/v1/maintenance/jobs",
        "/api/v1/backups/from-disk",
        "/api/v1/protection/targets",
        "/api/v1/plugins/",
        "/api/v1/settings/retention/run",
        "/api/v1/restores/",
    ):
        assert retired not in paths

    client = TestClient(app)
    assert client.get("/health").status_code == 200
