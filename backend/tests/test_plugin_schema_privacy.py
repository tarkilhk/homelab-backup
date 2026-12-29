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
