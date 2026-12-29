"""Exercise the production access boundary without starting Homelab Backup."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient

from app.core.access import AccessMiddleware

ORIGIN = "https://backup.example.test"
PREVIEW = "/api/v1/settings/retention/preview"
RUN = "/api/v1/settings/retention/run"


def identity(role: str = "viewer") -> dict[str, str]:
    return {
        "X-HB-Proxy-Token": "synthetic-proxy",
        "X-HB-User": "alice",
        "X-HB-Role": role,
        "X-HB-Expires": str(int(time.time()) + 600),
        "X-HB-Session-CSRF": "synthetic-session",
        "X-HB-CSRF": "synthetic-session",
        "Origin": ORIGIN,
    }


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    for name in ("proxy", "metrics"):
        secret = tmp_path / name
        secret.write_text(f"synthetic-{name}\n")
        monkeypatch.setenv(f"HB_{name.upper()}_TOKEN_FILE", str(secret))
    monkeypatch.setenv("HB_PUBLIC_ORIGIN", ORIGIN)
    app = FastAPI()
    app.add_middleware(AccessMiddleware)

    @app.get("/health")
    @app.get("/ready")
    @app.get("/metrics")
    def probe() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/api/v1/runs/")
    @app.post(PREVIEW)
    @app.api_route(RUN, methods=["POST", "PUT", "PATCH", "DELETE"])
    def private(request: Request, response: Response) -> dict[str, str]:
        # A route cannot enable shared caching on an authenticated response.
        response.headers["Cache-Control"] = "public"
        return {"user": request.state.actor, "role": request.state.role}

    return TestClient(app, follow_redirects=False)


def test_only_exact_health_routes_are_public(client: TestClient) -> None:
    for path in ("/health", "/ready"):
        assert client.get(path).json() == {"ok": True}
        assert client.post(path).status_code == 401
    for path in ("/health/details", "/ready/", "/api/v1/runs/", "/docs", "/openapi.json"):
        response = client.get(path)
        assert response.status_code == 401
        assert response.headers["cache-control"] == "no-store"


def test_metrics_use_a_separate_bearer_credential(client: TestClient) -> None:
    metrics = {"Authorization": "Bearer synthetic-metrics"}
    assert client.get("/metrics", headers=metrics).json() == {"ok": True}
    assert client.get("/metrics", headers=identity("operator")).status_code == 401
    assert (
        client.get("/metrics", headers={"Authorization": "Bearer synthetic-proxy"}).status_code
        == 401
    )
    assert client.post("/metrics", headers=metrics).status_code == 401
    assert client.get("/api/v1/runs/", headers=metrics).status_code == 401


@pytest.mark.parametrize("name", ["proxy", "metrics"])
def test_missing_unreadable_empty_or_rotated_secret_denies_old_token(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    path = tmp_path / name
    url = "/metrics" if name == "metrics" else "/api/v1/runs/"
    headers = {"Authorization": "Bearer synthetic-metrics"} if name == "metrics" else identity()
    assert client.get(url, headers=headers).status_code == 200
    for value in ("new-secret", "\n", "  "):
        path.write_text(value)
        assert client.get(url, headers=headers).status_code == 401
    path.unlink()
    assert client.get(url, headers=headers).status_code == 401
    monkeypatch.delenv(f"HB_{name.upper()}_TOKEN_FILE")
    assert client.get(url, headers=headers).status_code == 401


@pytest.mark.parametrize(
    "name,value",
    [
        ("X-HB-Proxy-Token", ""),
        ("X-HB-Proxy-Token", "forged"),
        ("X-HB-User", ""),
        ("X-HB-Role", "admin"),
        ("X-HB-Role", "viewer,operator"),
        ("X-HB-Expires", "NaN"),
        ("X-HB-Expires", "0"),
        ("X-HB-Expires", "9" * 5000),
    ],
)
def test_untrusted_identity_is_rejected(client: TestClient, name: str, value: str) -> None:
    headers = identity("operator")
    headers[name] = value
    response = client.get("/api/v1/runs/", headers=headers)
    assert response.status_code == 401
    assert "synthetic" not in response.text


def test_spoofed_headers_and_browser_cookies_cannot_authenticate(client: TestClient) -> None:
    headers = identity("operator")
    del headers["X-HB-Proxy-Token"]
    headers["Cookie"] = "session=synthetic-proxy; __Host-hb-csrf=synthetic-session"
    assert client.post(RUN, headers=headers).status_code == 401
    duplicate = [*identity().items(), ("X-HB-Role", "operator")]
    assert client.get("/api/v1/runs/", headers=duplicate).status_code == 401


def test_proxy_identity_is_checked_on_every_request(client: TestClient) -> None:
    headers = identity()
    del headers["Origin"]
    del headers["X-HB-CSRF"]
    response = client.get("/api/v1/runs/", headers=headers)
    assert response.json() == {"user": "alice", "role": "viewer"}
    assert response.headers["cache-control"] == "no-store"
    headers["X-HB-Expires"] = str(int(time.time()))
    assert client.get("/api/v1/runs/", headers=headers).status_code == 401


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_only_operator_can_mutate(client: TestClient, method: str) -> None:
    assert client.request(method, RUN, headers=identity()).status_code == 403
    response = client.request(method, RUN, headers=identity("operator"))
    assert response.json() == {"user": "alice", "role": "operator"}


def test_viewer_preview_exception_is_narrow(client: TestClient) -> None:
    assert client.post(PREVIEW, headers=identity()).status_code == 200
    assert client.post(PREVIEW + "/other", headers=identity()).status_code == 403
    assert client.put(PREVIEW, headers=identity()).status_code == 403


@pytest.mark.parametrize("url,role", [(RUN, "operator"), (PREVIEW, "viewer")])
def test_all_posts_require_one_matching_origin_and_session_token(
    client: TestClient, url: str, role: str
) -> None:
    for name in ("Origin", "X-HB-Session-CSRF", "X-HB-CSRF"):
        headers = identity(role)
        del headers[name]
        assert client.post(url, headers=headers).status_code == 403
        headers[name] = "other-session"
        assert client.post(url, headers=headers).status_code == 403
        headers[name] = identity(role)[name]
        duplicate = [*headers.items(), (name, "other-session")]
        assert client.post(url, headers=duplicate).status_code == 403


def test_foreign_origin_rejected_without_cors(client: TestClient) -> None:
    headers = identity("operator")
    headers["Origin"] = ORIGIN + ".untrusted.test"
    for method in ("GET", "OPTIONS", "POST"):
        response = client.request(method, RUN, headers=headers)
        assert response.status_code == 403
        assert "access-control-allow-origin" not in response.headers


def test_no_public_origin_means_no_writes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HB_PUBLIC_ORIGIN")
    assert client.post(RUN, headers=identity("operator")).status_code == 403
    for origin in ("null", "*", "https://*", "https://example.test/path"):
        monkeypatch.setenv("HB_PUBLIC_ORIGIN", origin)
        assert (
            client.post(RUN, headers={**identity("operator"), "Origin": origin}).status_code == 403
        )


def test_granted_requests_do_not_pass_credentials_to_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proxy = tmp_path / "proxy"
    proxy.write_text("synthetic-proxy")
    monkeypatch.setenv("HB_PROXY_TOKEN_FILE", str(proxy))
    app = FastAPI()
    app.add_middleware(AccessMiddleware)

    @app.get("/api/v1/inspect")
    def inspect(request: Request) -> list[str]:
        return list(request.headers)

    headers = {**identity(), "Cookie": "session=private", "Authorization": "Bearer private"}
    del headers["Origin"]
    names = TestClient(app).get("/api/v1/inspect", headers=headers).json()
    assert all(not key.startswith("x-hb-") for key in names)
    assert "cookie" not in names
    assert "authorization" not in names
