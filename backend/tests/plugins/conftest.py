"""Shared fixtures for plugin HTTP profile contract tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import pytest

ProfileWriter = Callable[[dict[str, dict[str, Any]]], Path]


@pytest.fixture()
def write_source_profiles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> ProfileWriter:
    """Write a synthetic HB_PROFILES_FILE in tmp_path and point the app at it."""

    def _write(profiles: dict[str, dict[str, Any]]) -> Path:
        profiles_path = tmp_path / "approved.json"
        profiles_path.write_text(json.dumps(profiles), encoding="utf-8")
        monkeypatch.setenv("HB_PROFILES_FILE", str(profiles_path))
        return profiles_path

    return _write


@pytest.fixture(autouse=True)
def plugin_api_session(monkeypatch, request):
    """Simulate the proxy only on in-process application requests in HTTP tests."""
    if "app" not in vars(request.module):
        return
    import httpx
    from fastapi.testclient import TestClient

    from app.main import app

    headers = request.getfixturevalue("proxy_headers")
    init = TestClient.__init__
    handle = httpx.ASGITransport.handle_async_request

    def with_session(self, application, *args, **kwargs):
        if application is app:
            kwargs["headers"] = {**headers, **kwargs.get("headers", {})}
        init(self, application, *args, **kwargs)

    async def dispatch(self, req):
        if self.app is app:
            req.headers.update(headers)
        return await handle(self, req)

    monkeypatch.setattr(TestClient, "__init__", with_session)
    monkeypatch.setattr(httpx.ASGITransport, "handle_async_request", dispatch)
