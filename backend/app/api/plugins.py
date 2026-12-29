"""Plugins discovery API."""

from __future__ import annotations

import json
from typing import Any, Dict, List

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app.core import profiles
from app.core.plugins.loader import get_plugin_schema_path, list_plugins

router = APIRouter(prefix="/plugins", tags=["plugins"])


@router.get("/", response_model=List[dict])
def list_available_plugins() -> List[dict]:
    """List plugins available in the backend registry."""
    return list_plugins()


@router.get("/{key}/schema")
def get_plugin_schema(key: str) -> JSONResponse:
    """Return the JSON schema for a plugin so the UI can render forms."""
    schema_path = get_plugin_schema_path(key)
    if not schema_path:
        raise HTTPException(status_code=404, detail="Schema not found for plugin")
    with open(schema_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return JSONResponse(content=data)


@router.get("/profiles")
def available_profiles() -> list[dict[str, str]]:
    return [
        {"profile_id": p.profile_id, "plugin_name": p.plugin_name}
        for p in profiles.read_profiles().values()
    ]


@router.post("/{key}/test")
async def test_plugin_connectivity(
    key: str, ref: profiles.ProfileRef, request: Request
) -> dict[str, Any]:
    if request.query_params:
        raise HTTPException(status_code=422, detail="Overrides are forbidden")
    return await profiles.probe(profiles.resolve(ref.profile_id, key))
