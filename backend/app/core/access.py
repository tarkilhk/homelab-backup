"""Require a verified proxy session for the application and separate metrics access."""

from __future__ import annotations

import os
import time
from pathlib import Path
from secrets import compare_digest
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send


def _single(headers: Headers, name: str) -> str:
    """Ambiguous, folded or empty credentials never grant access."""
    values = headers.getlist(name)
    if len(values) != 1:
        return ""
    value = values[0]
    if not value.isascii() or not value.isprintable() or "," in value or value.strip() != value:
        return ""
    return value


def _matches(expected: str, supplied: str) -> bool:
    return bool(expected and supplied and compare_digest(expected, supplied))


def _file_matches(variable: str, supplied: str) -> bool:
    """Read the currently mounted credential, including after rotation."""
    path = os.getenv(variable)
    if not path or not supplied:
        return False
    try:
        expected = Path(path).read_text(encoding="ascii").rstrip("\r\n")
    except (OSError, UnicodeError):
        return False
    return _matches(expected, supplied) and expected.isprintable() and " " not in expected


def _same_origin(origin: str) -> bool:
    if not origin or origin != os.getenv("HB_PUBLIC_ORIGIN") or "*" in origin:
        return False
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    return (
        parsed.scheme in {"https", "http"}
        and bool(parsed.hostname)
        and parsed.username is None
        and origin == f"{parsed.scheme}://{parsed.netloc}"
    )


async def _authorize(scope: Scope) -> int | None:
    path = scope["path"]
    method = scope["method"]
    read = method in {"GET", "HEAD"}
    if read and path in {"/health", "/ready"}:
        return None

    headers = Headers(scope=scope)
    if path == "/metrics":
        scheme, _, token = _single(headers, "authorization").partition(" ")
        if (
            read
            and scheme.lower() == "bearer"
            and await run_in_threadpool(_file_matches, "HB_METRICS_TOKEN_FILE", token)
        ):
            return None
        return 401

    if not await run_in_threadpool(
        _file_matches, "HB_PROXY_TOKEN_FILE", _single(headers, "x-hb-proxy-token")
    ):
        return 401

    actor = _single(headers, "x-hb-user")
    role = _single(headers, "x-hb-role")
    expires = _single(headers, "x-hb-expires")
    if not actor or role not in {"viewer", "operator"}:
        return 401
    if not expires.isdecimal() or len(expires) > 12 or int(expires) <= time.time():
        return 401

    if (not read or "origin" in headers) and not _same_origin(_single(headers, "origin")):
        return 403
    if not read:
        preview = method == "POST" and path == "/api/v1/settings/retention/preview"
        if role != "operator" and not preview:
            return 403
        if not _matches(_single(headers, "x-hb-session-csrf"), _single(headers, "x-hb-csrf")):
            return 403

    scope.setdefault("state", {}).update(actor=actor, role=role)
    return None


class AccessMiddleware:
    """Gate all application routes, including documentation and future endpoints."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def no_store(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        denied = await _authorize(scope)
        if denied is not None:
            detail = "Authentication required" if denied == 401 else "Forbidden"
            await JSONResponse({"detail": detail}, status_code=denied)(scope, receive, no_store)
            return
        # Only the verified actor and role are needed downstream.
        scope["headers"] = [
            (key, value)
            for key, value in scope["headers"]
            if not key.lower().startswith(b"x-hb-")
            and key.lower() not in {b"cookie", b"authorization"}
        ]
        await self.app(scope, receive, no_store)
