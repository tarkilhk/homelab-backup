"""Resolve operator-selected references against the infrastructure-owned source file."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field

from app.core.plugins import loader

# These require host execution privileges unavailable to the web scheduler.
BLOCKED_PLUGINS = {"gitea", "vaultwarden", "wordpress"}
ID_PATTERN = r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$"


class ProfileRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_id: str = Field(pattern=ID_PATTERN)


class ProfileError(ValueError):
    """Never include raw values or parser exceptions in operator-facing errors."""


@dataclass(frozen=True)
class SourceProfile:
    profile_id: str
    plugin_name: str
    config: dict[str, Any] = field(repr=False)


def read_profiles() -> dict[str, SourceProfile]:
    filename = os.getenv("HB_PROFILES_FILE")
    if not filename:
        return {}
    try:
        raw = json.loads(Path(filename).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ProfileError("Cannot read the source profiles file") from None
    if not isinstance(raw, dict):
        raise ProfileError("Invalid source profiles file")
    profiles = {}
    for key, item in raw.items():
        if (
            not re.fullmatch(ID_PATTERN, key)
            or not isinstance(item, dict)
            or set(item) != {"plugin_name", "config"}
        ):
            raise ProfileError("Invalid source profile")
        plugin = item["plugin_name"]
        config = item["config"]
        if (
            not isinstance(plugin, str)
            or not re.fullmatch(r"[a-z0-9_]+", plugin)
            or not isinstance(config, dict)
        ):
            raise ProfileError("Invalid source profile")
        if plugin in BLOCKED_PLUGINS or config.get("mode", "source") != "source":
            continue
        profiles[key] = SourceProfile(key, plugin, config)
    return profiles


def resolve(profile_id: str, plugin_name: str | None = None) -> SourceProfile:
    profile = read_profiles().get(profile_id)
    if profile is None or (plugin_name is not None and profile.plugin_name != plugin_name):
        raise ProfileError("No matching approved source profile")
    path = loader.get_plugin_schema_path(profile.plugin_name)
    if not path:
        raise ProfileError("Plugin schema unavailable")
    try:
        schema = json.loads(Path(path).read_text(encoding="utf-8"))
        jsonschema.validate(profile.config, schema)
    except (OSError, ValueError, jsonschema.ValidationError, jsonschema.SchemaError):
        raise ProfileError("Source profile does not match the plugin schema") from None
    return profile


def bound_source(plugin_name: str | None, binding: str | None) -> SourceProfile:
    if plugin_name and binding:
        try:
            ref = ProfileRef.model_validate_json(binding)
        except ValueError:
            pass
        else:
            return resolve(ref.profile_id, plugin_name)
    raise ProfileError("Target requires an approved source profile")


async def probe(profile: SourceProfile) -> dict[str, Any]:
    """Only publish fixed diagnostics. Plugin exceptions can include credentials."""
    try:
        plugin = loader.get_plugin(profile.plugin_name)
        if await plugin.test(profile.config) is True:
            return {"ok": True}
    except TimeoutError:
        return {"ok": False, "error": "Connection timed out"}
    except PermissionError:
        return {"ok": False, "error": "Source access denied"}
    except ConnectionError:
        return {"ok": False, "error": "Cannot connect to the approved source"}
    except (ValueError, FileNotFoundError):
        return {"ok": False, "error": "Check the approved source configuration"}
    except Exception:
        pass
    return {"ok": False, "error": "Connection test failed"}
