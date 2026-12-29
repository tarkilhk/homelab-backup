"""Root conftest for tests directory."""

from __future__ import annotations

import io
import json
import sqlite3
import zipfile

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base


@pytest.fixture()
def make_servarr_zip(tmp_path):
    """Build a structurally valid Servarr backup archive for plugin tests."""

    def build(database_name: str) -> bytes:
        database_path = tmp_path / database_name
        with sqlite3.connect(database_path) as connection:
            connection.execute("CREATE TABLE proof (id INTEGER PRIMARY KEY, value TEXT)")
            connection.execute("INSERT INTO proof(value) VALUES ('restorable')")
        database_bytes = database_path.read_bytes()
        database_path.unlink()

        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w") as archive:
            archive.writestr("Config.xml", "<Config><ApiKey>test-key</ApiKey></Config>")
            archive.writestr("INFO", "Version: test\nCreated: now\n")
            archive.writestr(database_name, database_bytes)
        return payload.getvalue()

    return build


@pytest.fixture()
def db_session(approved_profile) -> Session:
    """Provide a test DB session."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    # Ensure models are imported
    import app.models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    try:
        yield TestingSessionLocal()
    finally:
        Base.metadata.drop_all(bind=engine)


@pytest.fixture
def approved_profile(monkeypatch, tmp_path_factory):
    """Mount a disposable source profile. There are no usable network credentials."""
    tmp_path = tmp_path_factory.mktemp("profiles")
    path = tmp_path / "approved.json"
    monkeypatch.setenv("HB_PROFILES_FILE", str(path))

    def write(plugin, config):
        monkeypatch.setenv("HB_PROFILES_FILE", str(path))
        path.write_text(json.dumps({"test": {"plugin_name": plugin, "config": config}}))
        return "test"

    write(
        "profilarr",
        {
            "mode": "source",
            "database_path": str(tmp_path / "missing.db"),
            "repository_path": str(tmp_path / "missing-repo"),
        },
    )
    return write


@pytest.fixture
def proxy_headers(tmp_path_factory, monkeypatch):
    import time

    token = tmp_path_factory.mktemp("auth") / "proxy-token"
    token.write_text("test-channel")
    monkeypatch.setenv("HB_PROXY_TOKEN_FILE", str(token))
    monkeypatch.setenv("HB_PUBLIC_ORIGIN", "https://console.invalid")
    return {
        "Origin": "https://console.invalid",
        "X-HB-Proxy-Token": "test-channel",
        "X-HB-Role": "operator",
        "X-HB-User": "test-user",
        "X-HB-Expires": str(int(time.time()) + 600),
        "X-HB-Session-CSRF": "session-marker",
        "X-HB-CSRF": "session-marker",
    }


@pytest.fixture
def inline_capture(monkeypatch, tmp_path):
    """Keep synthetic plugin doubles in this test interpreter and under tmp_path."""
    from app.core import capture, scheduler

    monkeypatch.setattr(capture, "_repository", lambda: tmp_path)
    monkeypatch.setattr("app.services.storage.repository_root", lambda: tmp_path)
    monkeypatch.setattr(scheduler, "run_capture", capture._capture)
