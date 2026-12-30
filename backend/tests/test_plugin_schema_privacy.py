"""Check the credential metadata consumed by schema-driven target forms."""

import json
from pathlib import Path

import pytest

SCHEMAS = sorted((Path(__file__).parents[1] / "app" / "plugins").glob("*/schema.json"))


@pytest.mark.parametrize("path", SCHEMAS, ids=lambda path: path.parent.name)
def test_credentials_are_write_only_and_never_prepopulated(path: Path) -> None:
    schema = json.loads(path.read_text(encoding="utf-8"))
    for name, field in schema["properties"].items():
        if name.endswith(("password", "token", "api_key", "secret", "private_key")):
            assert field.get("writeOnly") is True, name
        if field.get("writeOnly"):
            assert field.keys().isdisjoint(
                {"default", "example", "examples", "const", "enum"}
            ), name


@pytest.mark.parametrize("path", SCHEMAS, ids=lambda path: path.parent.name)
def test_reject_unclassified_source_fields(path):
    from app.core.profiles import BLOCKED_PLUGINS

    if path.parent.name not in BLOCKED_PLUGINS:
        assert json.loads(path.read_text()).get("additionalProperties") is False


def test_schema_lookup_never_accepts_paths_or_unknown_plugins(monkeypatch):
    from app.core.plugins import loader

    monkeypatch.setattr(loader.os.path, "exists", lambda _: True)
    assert loader.get_plugin_schema_path("..") is None
    assert loader.get_plugin_schema_path("unregistered") is None
