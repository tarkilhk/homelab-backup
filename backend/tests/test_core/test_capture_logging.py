"""Synthetic failures must not put secrets in plugin or discovery logs."""

import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.core.plugins import loader
from app.core.plugins.base import BackupContext
from app.core.plugins.sidecar import write_backup_sidecar

_MARKER = "synthetic-private-marker"


def _assert_private(caplog: pytest.LogCaptureFixture) -> None:
    assert caplog.records
    assert _MARKER not in repr([vars(record) for record in caplog.records])
    assert all(record.exc_info is None for record in caplog.records)


@pytest.mark.parametrize(
    "plugin_name", ["postgresql", "calcom", "vaultwarden", "gitea", "pihole", "mysql", "wordpress"]
)
@pytest.mark.asyncio
async def test_capture_logs_exclude_config_vendor_output_and_tracebacks(
    plugin_name: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    caplog.set_level(logging.INFO)
    plugin = loader.get_plugin(plugin_name)
    config = {
        "mode": "source",
        "host": f"{_MARKER}.invalid",
        "port": 5432,
        "database": "example",
        "user": "backup",
        "password": _MARKER,
    }
    failure = AsyncMock(side_effect=OSError(_MARKER))
    if plugin_name in {"gitea", "vaultwarden"}:
        monkeypatch.setattr(plugin, "_backup_transaction", failure)
    elif plugin_name == "postgresql":
        monkeypatch.setattr("app.plugins.postgresql.plugin.probe_postgresql", failure)
    elif plugin_name == "calcom":
        monkeypatch.setattr(plugin, "_capture_backup_attempt", failure)
    elif plugin_name == "pihole":
        config = {"base_url": f"https://{_MARKER}.invalid", "password": _MARKER}
        monkeypatch.setattr(plugin, "_download_teleporter", failure)
    elif plugin_name == "mysql":
        config.update(port=3306, ssl_mode="REQUIRED")
        identity = SimpleNamespace(server_version="8.4.0", shell_version="8.4.0")
        monkeypatch.setattr(
            "app.plugins.mysql.plugin.probe_mysql", AsyncMock(return_value=identity)
        )
        monkeypatch.setattr("app.plugins.mysql.plugin.BACKUP_BASE_PATH", str(tmp_path))
        monkeypatch.setattr("asyncio.create_subprocess_exec", failure)
    elif plugin_name == "wordpress":
        config = {"site_path": str(tmp_path / _MARKER)}
        proc = SimpleNamespace(
            returncode=1, communicate=AsyncMock(return_value=(_MARKER.encode(), _MARKER.encode()))
        )
        monkeypatch.setattr("asyncio.create_subprocess_exec", AsyncMock(return_value=proc))
    with pytest.raises((OSError, RuntimeError)):
        await plugin.backup(BackupContext(job_id="1", target_id="1", config=config))
    if plugin_name != "wordpress":
        failure.assert_awaited_once()
    _assert_private(caplog)


@pytest.mark.asyncio
async def test_invoice_probe_logs_exclude_source_url(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    plugin = loader.get_plugin("invoiceninja")
    monkeypatch.setattr(
        httpx.AsyncClient, "get", AsyncMock(side_effect=httpx.ConnectError(_MARKER))
    )
    with pytest.raises(ConnectionError):
        await plugin.test({"base_url": f"https://{_MARKER}.invalid", "token": _MARKER})
    _assert_private(caplog)


def test_discovery_excludes_import_error_details(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(_name: str) -> None:
        raise ImportError(_MARKER)

    monkeypatch.setattr(loader, "importlib", SimpleNamespace(import_module=fail))
    assert not loader._discover_plugins()
    _assert_private(caplog)


def test_sidecar_log_excludes_writer_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    artifact = tmp_path / "artifact"
    artifact.write_bytes(b"test data")
    plugin = loader.get_plugin("postgresql")

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError(_MARKER)

    monkeypatch.setattr("app.core.plugins.sidecar.json.dump", fail)
    with pytest.raises(OSError):
        write_backup_sidecar(
            str(artifact), plugin, BackupContext(job_id="1", target_id="1", config={})
        )
    _assert_private(caplog)


@pytest.mark.asyncio
async def test_observer_failures_do_not_log_private_payloads(monkeypatch, caplog):
    from app.services import storage

    async def failed_observation(**kwargs):
        raise RuntimeError(_MARKER)

    def failed_write(*args, **kwargs):
        raise OSError(_MARKER)

    monkeypatch.setattr(storage, "observe_once", failed_observation)
    monkeypatch.setattr(storage, "save_observation", failed_write)
    await storage.run_observer(max_iterations=1)
    _assert_private(caplog)
