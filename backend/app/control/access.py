"""Strict authentication isolation between browser sessions, worker sync, and metrics."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from secrets import compare_digest

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.access import _file_matches, _matches, _same_origin, _single

_WORKER_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$")
WORKER_SYNC_PATH = "/api/v1/worker/sync"


def _match_worker_token(supplied: str) -> str | None:
    """Resolve the exact worker_id bound to `supplied` from HB_WORKER_TOKENS_FILE.

    Reads the mounted JSON mapping per request so token rotation and revocation
    apply immediately without touching the catalog database.
    """
    path = os.getenv("HB_WORKER_TOKENS_FILE")
    if not path or not supplied:
        return None
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    matched: str | None = None
    for worker_id, expected in raw.items():
        if (
            not isinstance(worker_id, str)
            or not _WORKER_ID_RE.fullmatch(worker_id)
            or not isinstance(expected, str)
            or not expected
            or not expected.isascii()
            or not expected.isprintable()
            or " " in expected
        ):
            continue
        if compare_digest(expected, supplied):
            matched = worker_id
    return matched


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

    # Isolate worker sync strictly to exact POST /api/v1/worker/sync with a per-worker bearer token.
    if path == WORKER_SYNC_PATH:
        if method != "POST":
            return 405
        # Browser session headers never authorize worker sync.
        scheme, _, token = _single(headers, "authorization").partition(" ")
        if scheme.lower() != "bearer" or not token:
            return 401
        worker_id = await run_in_threadpool(_match_worker_token, token)
        if not worker_id:
            return 401
        scope.setdefault("state", {}).update(worker_id=worker_id, principal_type="worker")
        return None

    # Opt-in single-operator LAN mode (no external IdP / session verifier).
    # Worker sync and /metrics above still strictly require their own bearer tokens.
    auth_mode = os.getenv("HB_AUTH_MODE", "proxy").strip().lower()
    if auth_mode == "lan":
        if (not read or "origin" in headers) and not _same_origin(_single(headers, "origin")):
            return 403
        scope.setdefault("state", {}).update(
            actor="operator", role="operator", principal_type="browser"
        )
        return None

    # Default mode: all other endpoints require a verified browser proxy session.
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
        if role != "operator":
            return 403
        if not _matches(_single(headers, "x-hb-session-csrf"), _single(headers, "x-hb-csrf")):
            return 403

    scope.setdefault("state", {}).update(actor=actor, role=role, principal_type="browser")
    return None


class ControlAccessMiddleware:
    """Gate all control-plane routes with strict credential separation."""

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
            detail = (
                "Authentication required"
                if denied == 401
                else "Method not allowed" if denied == 405 else "Forbidden"
            )
            await JSONResponse({"detail": detail}, status_code=denied)(scope, receive, no_store)
            return

        scope["headers"] = [
            (key, value)
            for key, value in scope["headers"]
            if not key.lower().startswith(b"x-hb-")
            and key.lower() not in {b"cookie", b"authorization"}
        ]
        await self.app(scope, receive, no_store)
