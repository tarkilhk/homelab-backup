"""End-to-end tests for native backup API adapters, Termix AES-GCM, and SQLite auto-exclude/multi-DB."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import subprocess
import tarfile
import threading
import zipfile
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.control.cli import load_worker_profiles
from app.control.recovery_manual import (
    render_recovery_manual,
    verify_recovery_manual,
)
from app.control.worker import LocalExportProfile


def _make_sqlite_db(path: Path, table: str, values: list[str], *, wal: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(path)) as conn:
        if wal:
            conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, val TEXT NOT NULL);")
        conn.executemany(f"INSERT INTO {table} (val) VALUES (?);", [(v,) for v in values])
        conn.commit()


def _make_zip(path: Path, members: dict[str, bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)


def _extract_command(manual_text: str, prefix: str) -> str:
    for line in manual_text.splitlines():
        stripped = line.strip()
        if stripped.startswith(prefix):
            return stripped
    raise AssertionError(f"Expected command starting with {prefix!r} in:\n{manual_text}")


def _run_manual_shell(cmd: str, cwd: Path) -> None:
    subprocess.run(["/bin/sh", "-ec", cmd], cwd=cwd, check=True)


# ---------------------------------------------------------------------------
# 1. Servarr (HTTP download + config_xml key + DELETE cleanup + corrupt check)
# ---------------------------------------------------------------------------
def test_servarr_native_backup_and_recovery_manual(tmp_path: Path) -> None:
    api_key = "servarr-secret-key-999"
    cfg_dir = tmp_path / "radarr_cfg"
    cfg_dir.mkdir()
    config_xml = cfg_dir / "config.xml"
    config_xml.write_text(f"<Config><ApiKey>{api_key}</ApiKey></Config>\n", encoding="utf-8")

    sample_db = tmp_path / "radarr_src.db"
    _make_sqlite_db(sample_db, "Movies", ["Dune", "Arrival"])
    zip_path = tmp_path / "radarr_backup_v6.zip"
    _make_zip(
        zip_path,
        {
            "config.xml": config_xml.read_bytes(),
            "radarr.db": sample_db.read_bytes(),
        },
    )
    zip_bytes = zip_path.read_bytes()

    state: dict[str, Any] = {
        "backups": [
            {
                "id": 1,
                "name": "radarr_backup_old.zip",
                "path": "/backup/manual/radarr_backup_old.zip",
                "type": "manual",
                "time": "2026-01-01T00:00:00Z",
            }
        ],
        "deleted": [],
        "corrupt_mode": False,
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _auth_ok(self) -> bool:
            if self.headers.get("X-Api-Key") != api_key:
                self.send_response(401)
                self.end_headers()
                return False
            return True

        def do_GET(self) -> None:
            if not self._auth_ok():
                return
            if self.path == "/api/v3/system/status":
                body = json.dumps({"version": "6.3.1.99999"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/api/v3/system/backup":
                body = json.dumps(state["backups"]).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/api/v3/command/42":
                body = json.dumps(
                    {"id": 42, "status": "completed", "result": "successful"}
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/backup/manual/radarr_backup_new.zip":
                payload = zip_bytes
                if state["corrupt_mode"]:
                    corrupt_zip = tmp_path / "corrupt.zip"
                    _make_zip(
                        corrupt_zip,
                        {"config.xml": b"<Config/>", "radarr.db": b"NOT-A-SQLITE-DB"},
                    )
                    payload = corrupt_zip.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.end_headers()
                self.wfile.write(payload)
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self) -> None:
            if not self._auth_ok():
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw)
            if self.path == "/api/v3/command" and payload.get("name") == "Backup":
                state["backups"].append(
                    {
                        "id": 2,
                        "name": "radarr_backup_new.zip",
                        "path": "/backup/manual/radarr_backup_new.zip",
                        "type": "manual",
                        "time": "2026-12-30T12:00:00Z",
                    }
                )
                body = json.dumps({"id": 42, "status": "queued"}).encode()
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_DELETE(self) -> None:
            if not self._auth_ok():
                return
            if self.path == "/api/v3/system/backup/2":
                state["deleted"].append(2)
                state["backups"] = [b for b in state["backups"] if b["id"] != 2]
                self.send_response(200)
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base_url = f"http://127.0.0.1:{srv.server_port}"
        restore_dest = tmp_path / "restored_radarr_cfg"
        restore_dest.mkdir()
        profiles_json = tmp_path / "profiles.json"
        profiles_json.write_text(
            json.dumps(
                [
                    {
                        "profile_id": "radarr",
                        "service_id": str(uuid4()),
                        "source_id": str(uuid4()),
                        "plugin_name": "radarr",
                        "display_name": "Radarr",
                        "tier": "other",
                        "version": "6.3.1",
                        "scope_summary": "Official Radarr native backup archive",
                        "servarr": {
                            "base_url": base_url,
                            "api_prefix": "/api/v3",
                            "config_xml": str(config_xml),
                            "host_config_path": str(restore_dest),
                            "poll_interval_seconds": 0.05,
                        },
                    }
                ]
            ),
            encoding="utf-8",
        )
        loaded = load_worker_profiles(profiles_json, worker_id="docker")
        prof = loaded[0]
        assert isinstance(prof, LocalExportProfile)
        assert prof.check() is True

        snap_dir = tmp_path / "snap_radarr"
        (snap_dir / "data").mkdir(parents=True)
        assert prof.export_to_file is not None and prof.recovery_spec is not None
        prof.export_to_file(snap_dir / "data" / "export")
        assert state["deleted"] == [2]

        manual_bytes = render_recovery_manual(
            prof.recovery_spec, cut_time=datetime.now(timezone.utc)
        )
        verify_recovery_manual(
            manual_bytes,
            expected=manual_bytes,
            spec=prof.recovery_spec,
            forbidden_secrets=(api_key,),
        )
        manual_text = manual_bytes.decode("utf-8")
        # Execute the exact commands from RECOVERY.txt!
        _run_manual_shell(
            _extract_command(manual_text, "cp data/export ./radarr-backup.zip"), snap_dir
        )
        _run_manual_shell(_extract_command(manual_text, "mkdir -p ./unpacked && unzip"), snap_dir)
        _run_manual_shell(_extract_command(manual_text, "rm -f "), snap_dir)

        assert (restore_dest / "config.xml").read_text() == config_xml.read_text()
        with sqlite3.connect(str(restore_dest / "radarr.db")) as conn:
            assert conn.execute("PRAGMA integrity_check;").fetchone() == ("ok",)
            rows = [r[0] for r in conn.execute("SELECT val FROM Movies ORDER BY id;").fetchall()]
            assert rows == ["Dune", "Arrival"]

        # Corrupt SQLite inside Servarr ZIP MUST be rejected before upload!
        state["corrupt_mode"] = True
        with pytest.raises(RuntimeError, match="integrity|SQLite|ZIP"):
            prof.export_to_file(tmp_path / "bad_export")
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# 2. Bazarr (config_yaml key + backup_dir + DELETE cleanup + RECOVERY.txt)
# ---------------------------------------------------------------------------
def test_bazarr_native_backup_and_recovery_manual(tmp_path: Path) -> None:
    api_key = "bazarr-secret-key-777"
    cfg_dir = tmp_path / "bazarr_cfg"
    (cfg_dir / "config").mkdir(parents=True)
    backup_dir = cfg_dir / "backup"
    backup_dir.mkdir()
    config_yaml = cfg_dir / "config" / "config.yaml"
    config_yaml.write_text(
        f"auth:\n  apikey: {api_key}\ngeneral:\n  port: 6767\n", encoding="utf-8"
    )

    sample_db = tmp_path / "bazarr_src.db"
    _make_sqlite_db(sample_db, "table_movies", ["Blade Runner"])

    state: dict[str, Any] = {"files": [], "deleted": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _auth_ok(self) -> bool:
            if self.headers.get("X-API-KEY") != api_key:
                self.send_response(401)
                self.end_headers()
                return False
            return True

        def do_GET(self) -> None:
            if not self._auth_ok():
                return
            if self.path == "/api/system/status":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"data": {"bazarr_version": "1.5.7"}}).encode())
            elif self.path == "/api/system/backups":
                body = json.dumps({"data": [{"filename": f} for f in state["files"]]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self) -> None:
            if not self._auth_ok():
                return
            if self.path == "/api/system/backups":
                fname = "bazarr_backup_v1.5.7_2026.12.30_12.00.00.zip"
                _make_zip(
                    backup_dir / fname,
                    {
                        "config.yaml": config_yaml.read_bytes(),
                        "bazarr.db": sample_db.read_bytes(),
                    },
                )
                state["files"].append(fname)
                self.send_response(204)
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def do_DELETE(self) -> None:
            if not self._auth_ok():
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length)) if length else {}
            fname = body.get("filename")
            if self.path == "/api/system/backups" and fname in state["files"]:
                state["deleted"].append(fname)
                state["files"].remove(fname)
                self.send_response(204)
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        restore_dest = tmp_path / "restored_bazarr"
        (restore_dest / "db").mkdir(parents=True)
        (restore_dest / "config").mkdir(parents=True)
        profiles_json = tmp_path / "profiles.json"
        profiles_json.write_text(
            json.dumps(
                [
                    {
                        "profile_id": "bazarr",
                        "service_id": str(uuid4()),
                        "source_id": str(uuid4()),
                        "plugin_name": "bazarr",
                        "display_name": "Bazarr",
                        "tier": "other",
                        "version": "1.5.7",
                        "scope_summary": "Official Bazarr native backup archive",
                        "bazarr": {
                            "base_url": f"http://127.0.0.1:{srv.server_port}",
                            "config_yaml": str(config_yaml),
                            "backup_dir": str(backup_dir),
                            "host_config_path": str(restore_dest),
                            "poll_interval_seconds": 0.05,
                        },
                    }
                ]
            ),
            encoding="utf-8",
        )
        loaded = load_worker_profiles(profiles_json, worker_id="docker")
        prof = loaded[0]
        assert isinstance(prof, LocalExportProfile)
        assert prof.check() is True

        snap_dir = tmp_path / "snap_bazarr"
        (snap_dir / "data").mkdir(parents=True)
        assert prof.export_to_file is not None and prof.recovery_spec is not None
        prof.export_to_file(snap_dir / "data" / "export")
        assert len(state["deleted"]) == 1

        manual_bytes = render_recovery_manual(
            prof.recovery_spec, cut_time=datetime.now(timezone.utc)
        )
        verify_recovery_manual(
            manual_bytes,
            expected=manual_bytes,
            spec=prof.recovery_spec,
            forbidden_secrets=(api_key,),
        )
        manual_text = manual_bytes.decode("utf-8")
        _run_manual_shell(
            _extract_command(manual_text, "cp data/export ./bazarr-backup.zip"), snap_dir
        )
        _run_manual_shell(_extract_command(manual_text, "mkdir -p ./unpacked && unzip"), snap_dir)
        _run_manual_shell(_extract_command(manual_text, "rm -f "), snap_dir)

        assert (restore_dest / "config" / "config.yaml").read_text() == config_yaml.read_text()
        with sqlite3.connect(str(restore_dest / "db" / "bazarr.db")) as conn:
            assert conn.execute("PRAGMA integrity_check;").fetchone() == ("ok",)
            rows = [r[0] for r in conn.execute("SELECT val FROM table_movies;").fetchall()]
            assert rows == ["Blade Runner"]
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# 3. Jellyfin 10.11+ Backup API
# ---------------------------------------------------------------------------
def test_jellyfin_native_backup_and_recovery_manual(tmp_path: Path) -> None:
    api_key = "jellyfin-secret-token-555"
    key_file = tmp_path / "jellyfin.key"
    key_file.write_text(api_key + "\n", encoding="utf-8")
    backup_dir = tmp_path / "jellyfin_backups"
    backup_dir.mkdir()

    jf_db = tmp_path / "jellyfin_src.db"
    _make_sqlite_db(jf_db, "Users", ["tarkil"])

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _auth_ok(self) -> bool:
            auth = self.headers.get("Authorization", "")
            if f'Token="{api_key}"' not in auth:
                self.send_response(401)
                self.end_headers()
                return False
            return True

        def do_GET(self) -> None:
            if not self._auth_ok():
                return
            if self.path == "/System/Info":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"Version": "10.11.2"}).encode())
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            if not self._auth_ok():
                return
            if self.path == "/Backup/Create":
                fname = "jellyfin_backup_20261230.zip"
                _make_zip(
                    backup_dir / fname,
                    {
                        "manifest.json": json.dumps({"ServerVersion": "10.11.2"}).encode(),
                        "database/jellyfin.db": jf_db.read_bytes(),
                    },
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"Path": f"/config/data/backups/{fname}"}).encode())
                return
            self.send_response(404)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        restore_dest = tmp_path / "restored_jellyfin_backups"
        profiles_json = tmp_path / "profiles.json"
        profiles_json.write_text(
            json.dumps(
                [
                    {
                        "profile_id": "jellyfin_backups",
                        "service_id": str(uuid4()),
                        "source_id": str(uuid4()),
                        "plugin_name": "jellyfin",
                        "display_name": "Jellyfin",
                        "tier": "other",
                        "version": "10.11.2",
                        "scope_summary": "Official Jellyfin 10.11 database backup archive",
                        "jellyfin": {
                            "base_url": f"http://127.0.0.1:{srv.server_port}",
                            "api_key_file": str(key_file),
                            "backup_dir": str(backup_dir),
                            "host_backup_path": str(restore_dest),
                        },
                    }
                ]
            ),
            encoding="utf-8",
        )
        loaded = load_worker_profiles(profiles_json, worker_id="docker")
        prof = loaded[0]
        assert isinstance(prof, LocalExportProfile)
        assert prof.check() is True

        snap_dir = tmp_path / "snap_jf"
        (snap_dir / "data").mkdir(parents=True)
        assert prof.export_to_file is not None and prof.recovery_spec is not None
        prof.export_to_file(snap_dir / "data" / "export")

        manual_bytes = render_recovery_manual(
            prof.recovery_spec, cut_time=datetime.now(timezone.utc)
        )
        verify_recovery_manual(
            manual_bytes,
            expected=manual_bytes,
            spec=prof.recovery_spec,
            forbidden_secrets=(api_key,),
        )
        manual_text = manual_bytes.decode("utf-8")
        _run_manual_shell(
            _extract_command(manual_text, "cp data/export ./jellyfin_backups-jellyfin-backup.zip"),
            snap_dir,
        )
        _run_manual_shell(_extract_command(manual_text, "mkdir -p "), snap_dir)
        restored_zip = restore_dest / "jellyfin_backups-jellyfin-backup.zip"
        assert restored_zip.is_file()
        with zipfile.ZipFile(restored_zip) as zf:
            assert zf.testzip() is None
            assert "manifest.json" in zf.namelist()
            assert "database/jellyfin.db" in zf.namelist()
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# 4. Pi-hole v6 Teleporter API (auth + export + mandatory logout)
# ---------------------------------------------------------------------------
def test_pihole_teleporter_backup_and_logout(tmp_path: Path) -> None:
    pw = "pihole-secret-pw-321"
    pw_file = tmp_path / "pihole.env"
    pw_file.write_text(f"PIHOLE_PASSWORD={pw}\n", encoding="utf-8")

    gravity_db = tmp_path / "gravity_src.db"
    _make_sqlite_db(gravity_db, "adlist", ["https://example.org/hosts.txt"])
    teleporter_zip = tmp_path / "tp.zip"
    _make_zip(
        teleporter_zip,
        {
            "etc/pihole/pihole.toml": b"[dns]\nupstreams = ['1.1.1.1']\n",
            "etc/pihole/gravity.db": gravity_db.read_bytes(),
        },
    )
    tp_bytes = teleporter_zip.read_bytes()

    state: dict[str, Any] = {"logins": 0, "logouts": 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            if self.path == "/api/auth":
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length))
                if body.get("password") != pw:
                    self.send_response(401)
                    self.end_headers()
                    return
                state["logins"] += 1
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(
                    json.dumps({"session": {"valid": True, "sid": "sid-test-123"}}).encode()
                )
                return
            self.send_response(404)
            self.end_headers()

        def do_GET(self) -> None:
            if self.path == "/api/teleporter":
                if self.headers.get("X-FTL-SID") != "sid-test-123":
                    self.send_response(401)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.end_headers()
                self.wfile.write(tp_bytes)
                return
            self.send_response(404)
            self.end_headers()

        def do_DELETE(self) -> None:
            if self.path == "/api/auth" and self.headers.get("X-FTL-SID") == "sid-test-123":
                state["logouts"] += 1
                self.send_response(204)
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        profiles_json = tmp_path / "profiles.json"
        profiles_json.write_text(
            json.dumps(
                [
                    {
                        "profile_id": "pihole_vm_teleporter",
                        "service_id": str(uuid4()),
                        "source_id": str(uuid4()),
                        "plugin_name": "pihole",
                        "display_name": "Pi-hole VM",
                        "tier": "other",
                        "version": "6.1",
                        "scope_summary": "Official Pi-hole v6 Teleporter export",
                        "pihole": {
                            "base_url": f"http://127.0.0.1:{srv.server_port}",
                            "password_file": str(pw_file),
                            "password_key": "PIHOLE_PASSWORD",
                        },
                    }
                ]
            ),
            encoding="utf-8",
        )
        loaded = load_worker_profiles(profiles_json, worker_id="nas")
        prof = loaded[0]
        assert isinstance(prof, LocalExportProfile)
        assert prof.check() is True

        snap_dir = tmp_path / "snap_pihole"
        (snap_dir / "data").mkdir(parents=True)
        assert prof.export_to_file is not None and prof.recovery_spec is not None
        prof.export_to_file(snap_dir / "data" / "export")
        # Both probe and backup logged out cleanly.
        assert state["logins"] == 2
        assert state["logouts"] == 2

        manual_bytes = render_recovery_manual(
            prof.recovery_spec, cut_time=datetime.now(timezone.utc)
        )
        verify_recovery_manual(
            manual_bytes,
            expected=manual_bytes,
            spec=prof.recovery_spec,
            forbidden_secrets=(pw, "sid-test-123"),
        )
        manual_text = manual_bytes.decode("utf-8")
        _run_manual_shell(
            _extract_command(manual_text, "cp data/export ./pihole_vm_teleporter-teleporter.zip"),
            snap_dir,
        )
        assert (snap_dir / "pihole_vm_teleporter-teleporter.zip").is_file()
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# 5. Termix v2 AES-256-GCM envelope verification + tamper rejection
# ---------------------------------------------------------------------------
def _write_termix_envelope(plain_db: Path, enc_out: Path, key: bytes) -> None:
    plaintext = plain_db.read_bytes()
    iv = secrets.token_bytes(16)
    encryptor = Cipher(algorithms.AES(key), modes.GCM(iv)).encryptor()
    ciphertext = encryptor.update(plaintext) + encryptor.finalize()
    meta = {
        "version": "v2",
        "algorithm": "aes-256-gcm",
        "fingerprint": "termix-v2-systemcrypto",
        "keySource": "SystemCrypto",
        "dataSize": len(ciphertext),
        "iv": iv.hex(),
        "tag": encryptor.tag.hex(),
    }
    meta_bytes = json.dumps(meta).encode("utf-8")
    enc_out.write_bytes(len(meta_bytes).to_bytes(4, "big") + meta_bytes + ciphertext)


def test_termix_encrypted_db_validation_and_recovery_manual(tmp_path: Path) -> None:
    key = secrets.token_bytes(32)
    tx_dir = tmp_path / "termix_data"
    tx_dir.mkdir()
    (tx_dir / ".env").write_text(f"DATABASE_KEY={key.hex()}\n", encoding="utf-8")
    (tx_dir / ".opk").mkdir()
    (tx_dir / ".opk" / "config.yml").write_text("issuer: https://example.test\n", encoding="utf-8")

    plain_db = tmp_path / "termix_plain.sqlite"
    _make_sqlite_db(plain_db, "hosts", ["proxmox-01", "tarkilnas"])
    _write_termix_envelope(plain_db, tx_dir / "db.sqlite.encrypted", key)

    restore_dest = tmp_path / "restored_termix"
    profiles_json = tmp_path / "profiles.json"
    profiles_json.write_text(
        json.dumps(
            [
                {
                    "profile_id": "termix",
                    "service_id": str(uuid4()),
                    "source_id": str(uuid4()),
                    "plugin_name": "termix",
                    "display_name": "Termix",
                    "tier": "other",
                    "version": "2.3.2",
                    "scope_summary": "AES-256-GCM verified Termix encrypted SQLite state and .env key",
                    "termix": {
                        "data_dir": str(tx_dir),
                        "host_data_path": str(restore_dest),
                    },
                }
            ]
        ),
        encoding="utf-8",
    )
    loaded = load_worker_profiles(profiles_json, worker_id="docker")
    prof = loaded[0]
    assert isinstance(prof, LocalExportProfile)
    assert prof.check() is True

    snap_dir = tmp_path / "snap_termix"
    (snap_dir / "data").mkdir(parents=True)
    assert prof.export_to_file is not None and prof.recovery_spec is not None
    prof.export_to_file(snap_dir / "data" / "export")

    manual_bytes = render_recovery_manual(prof.recovery_spec, cut_time=datetime.now(timezone.utc))
    verify_recovery_manual(
        manual_bytes,
        expected=manual_bytes,
        spec=prof.recovery_spec,
        forbidden_secrets=(key.hex(),),
    )
    manual_text = manual_bytes.decode("utf-8")
    _run_manual_shell(_extract_command(manual_text, "mkdir -p ./unpacked && tar -xzf"), snap_dir)
    _run_manual_shell(_extract_command(manual_text, "mkdir -p " + str(restore_dest)), snap_dir)
    assert (restore_dest / ".env").read_text() == (tx_dir / ".env").read_text()
    assert (restore_dest / "db.sqlite.encrypted").read_bytes() == (
        tx_dir / "db.sqlite.encrypted"
    ).read_bytes()
    assert (restore_dest / ".opk" / "config.yml").is_file()

    # Tampering 1 byte in db.sqlite.encrypted MUST fail AES-GCM auth!
    raw = bytearray((tx_dir / "db.sqlite.encrypted").read_bytes())
    raw[-1] ^= 0xFF
    (tx_dir / "db.sqlite.encrypted").write_bytes(bytes(raw))
    with pytest.raises(RuntimeError, match="AES-GCM|authenticate"):
        prof.export_to_file(tmp_path / "bad_termix_export")


# ---------------------------------------------------------------------------
# 6. SQLite auto-exclude live DB/WAL from dirs + Multi-SQLite support
# ---------------------------------------------------------------------------
def test_sqlite_auto_excludes_live_db_and_supports_multi_db(tmp_path: Path) -> None:
    app_dir = tmp_path / "tautulli"
    app_dir.mkdir()
    db_main = app_dir / "tautulli.db"
    _make_sqlite_db(db_main, "sessions", ["Movie A", "Movie B"], wal=True)
    # Keep a WAL transaction open/uncheckpointed by touching -wal/-shm siblings if not present
    (app_dir / "tautulli.db-wal").write_bytes(b"fake-wal-bytes")
    (app_dir / "tautulli.db-shm").write_bytes(b"fake-shm-bytes")
    (app_dir / "config.ini").write_text("[General]\napi_enabled = 1\n", encoding="utf-8")

    # Overwrite with a fresh valid DB without corrupting WAL
    (app_dir / "tautulli.db-wal").unlink()
    (app_dir / "tautulli.db-shm").unlink()
    db_main.unlink()
    _make_sqlite_db(db_main, "sessions", ["Movie A", "Movie B"], wal=True)
    # Keep an active connection open so -wal & -shm genuinely exist on disk during backup!
    live_conn = sqlite3.connect(str(db_main))
    live_conn.execute("INSERT INTO sessions (val) VALUES ('Movie C');")
    live_conn.commit()
    try:
        profiles_json = tmp_path / "single.json"
        profiles_json.write_text(
            json.dumps(
                [
                    {
                        "profile_id": "tautulli",
                        "service_id": str(uuid4()),
                        "source_id": str(uuid4()),
                        "plugin_name": "tautulli",
                        "display_name": "Tautulli",
                        "tier": "other",
                        "version": "2.15",
                        "scope_summary": "Tautulli SQLite DB and config.ini",
                        "sqlite": {
                            "path": str(db_main),
                            "host_path": "/docker-apps/tautulli/tautulli.db",
                        },
                        "directories": {
                            "config": {"path": str(app_dir), "host_path": "/docker-apps/tautulli"}
                        },
                    }
                ]
            ),
            encoding="utf-8",
        )
        prof = load_worker_profiles(profiles_json, worker_id="docker")[0]
        assert isinstance(prof, LocalExportProfile)
        assert prof.check() is True
        export_out = tmp_path / "tautulli_export.tgz"
        assert prof.export_to_file is not None
        prof.export_to_file(export_out)

        with tarfile.open(export_out, "r:gz") as tar:
            names = set(tar.getnames())
            assert "database.sqlite" in names
            assert "files/config/config.ini" in names
            # Live DB & WAL/SHM MUST be auto-skipped from files/config/!
            assert "files/config/tautulli.db" not in names
            assert "files/config/tautulli.db-wal" not in names
            assert "files/config/tautulli.db-shm" not in names
            extracted = tmp_path / "tautulli_check.sqlite"
            extracted.write_bytes(tar.extractfile("database.sqlite").read())  # type: ignore[union-attr]
        with sqlite3.connect(str(extracted)) as c:
            assert c.execute("PRAGMA integrity_check;").fetchone() == ("ok",)
            vals = [r[0] for r in c.execute("SELECT val FROM sessions ORDER BY id;").fetchall()]
            assert vals == ["Movie A", "Movie B", "Movie C"]
    finally:
        live_conn.close()

    # Multi-SQLite databases test + executable RECOVERY.txt verification
    multi_dir = tmp_path / "multi_app"
    db1 = multi_dir / "main.db"
    db2 = multi_dir / "history.db"
    _make_sqlite_db(db1, "items", ["alpha"])
    _make_sqlite_db(db2, "events", ["evt1"])
    (multi_dir / "settings.json").write_text('{"ok": true}\n', encoding="utf-8")

    restore_db1 = tmp_path / "restored_multi" / "main.db"
    restore_db2 = tmp_path / "restored_multi" / "history.db"
    restore_db1.parent.mkdir()
    multi_json = tmp_path / "multi.json"
    multi_json.write_text(
        json.dumps(
            [
                {
                    "profile_id": "multi_sqlite_app",
                    "service_id": str(uuid4()),
                    "source_id": str(uuid4()),
                    "plugin_name": "multi",
                    "display_name": "Multi SQLite App",
                    "tier": "other",
                    "version": "1.0",
                    "scope_summary": "Two SQLite DBs + settings",
                    "sqlite": {
                        "databases": {
                            "main": {"path": str(db1), "host_path": str(restore_db1)},
                            "history": {"path": str(db2), "host_path": str(restore_db2)},
                        }
                    },
                    "directories": {
                        "cfg": {"path": str(multi_dir), "host_path": str(tmp_path / "restored_cfg")}
                    },
                }
            ]
        ),
        encoding="utf-8",
    )
    mprof = load_worker_profiles(multi_json, worker_id="docker")[0]
    assert isinstance(mprof, LocalExportProfile)
    assert mprof.check() is True

    snap_dir = tmp_path / "snap_multi"
    (snap_dir / "data").mkdir(parents=True)
    assert mprof.export_to_file is not None and mprof.recovery_spec is not None
    mprof.export_to_file(snap_dir / "data" / "export")

    manual_bytes = render_recovery_manual(mprof.recovery_spec, cut_time=datetime.now(timezone.utc))
    verify_recovery_manual(manual_bytes, expected=manual_bytes, spec=mprof.recovery_spec)
    manual_text = manual_bytes.decode("utf-8")
    _run_manual_shell(_extract_command(manual_text, "mkdir -p ./unpacked && tar -xzf"), snap_dir)
    for line in manual_text.splitlines():
        s = line.strip()
        if s.startswith("rm -f "):
            _run_manual_shell(s, snap_dir)
        elif s.startswith("mkdir -p ") and "&& cp -a ./unpacked/files/" in s:
            _run_manual_shell(s, snap_dir)

    with sqlite3.connect(str(restore_db1)) as c1, sqlite3.connect(str(restore_db2)) as c2:
        assert [r[0] for r in c1.execute("SELECT val FROM items;").fetchall()] == ["alpha"]
        assert [r[0] for r in c2.execute("SELECT val FROM events;").fetchall()] == ["evt1"]
    assert (tmp_path / "restored_cfg" / "settings.json").is_file()
    assert not (tmp_path / "restored_cfg" / "main.db").exists()
    assert not (tmp_path / "restored_cfg" / "history.db").exists()


# ---------------------------------------------------------------------------
# 7. v0.5.5 live regressions: Jellyfin 12.x JSON tables & PermissionError HTTP fallback
# ---------------------------------------------------------------------------
def test_jellyfin_12_json_table_backup_format(tmp_path: Path) -> None:
    api_key = "jellyfin12-secret-key"
    key_file = tmp_path / "jf12.key"
    key_file.write_text(api_key + "\n", encoding="utf-8")
    backup_dir = tmp_path / "jf12_backups"
    backup_dir.mkdir()
    state = {"bad_json": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            if self.path == "/Backup/Create":
                fname = "jellyfin_backup_12.4.zip"
                users_payload = b"{not-json" if state["bad_json"] else b'[{"Name":"tarkil"}]'
                _make_zip(
                    backup_dir / fname,
                    {
                        "manifest.json": json.dumps({"ServerVersion": "12.4.0"}).encode(),
                        "Database/Users.json": users_payload,
                        "Database/BaseItems.json": b"[]",
                    },
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"Path": f"/config/data/backups/{fname}"}).encode())
                return
            self.send_response(404)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        profiles_json = tmp_path / "jf12.json"
        profiles_json.write_text(
            json.dumps(
                [
                    {
                        "profile_id": "jellyfin_12",
                        "service_id": str(uuid4()),
                        "source_id": str(uuid4()),
                        "plugin_name": "jellyfin",
                        "display_name": "Jellyfin 12",
                        "tier": "other",
                        "version": "12.4.0",
                        "scope_summary": "Jellyfin 12.4 JSON backup",
                        "jellyfin": {
                            "base_url": f"http://127.0.0.1:{srv.server_port}",
                            "api_key_file": str(key_file),
                            "backup_dir": str(backup_dir),
                        },
                    }
                ]
            ),
            encoding="utf-8",
        )
        prof = load_worker_profiles(profiles_json, worker_id="docker")[0]
        assert isinstance(prof, LocalExportProfile) and prof.export_to_file is not None
        out = tmp_path / "jf12_out.zip"
        prof.export_to_file(out)
        assert out.is_file()

        state["bad_json"] = True
        with pytest.raises(RuntimeError, match="JSON table"):
            prof.export_to_file(tmp_path / "jf12_bad.zip")
    finally:
        srv.shutdown()
        srv.server_close()


def test_servarr_permission_error_falls_back_to_http_download(tmp_path: Path) -> None:
    api_key = "servarr-perm-key"
    key_file = tmp_path / "radarr.key"
    key_file.write_text(api_key + "\n", encoding="utf-8")

    # Simulate a root-only 0000 manual backup file inside backup_dir.
    backup_dir = tmp_path / "Backups" / "manual"
    backup_dir.mkdir(parents=True)
    unreadable = backup_dir / "radarr_backup_locked.zip"
    unreadable.write_bytes(b"locked")
    os.chmod(unreadable, 0o000)

    sample_db = tmp_path / "radarr_http.db"
    _make_sqlite_db(sample_db, "Movies", ["Interstellar"])
    http_zip = tmp_path / "http.zip"
    _make_zip(http_zip, {"config.xml": b"<Config/>", "radarr.db": sample_db.read_bytes()})
    http_zip_bytes = http_zip.read_bytes()

    state: dict[str, Any] = {"backups": [], "http_downloads": 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/api/v3/system/backup":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(state["backups"]).encode())
            elif self.path == "/api/v3/command/9":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"id": 9, "status": "completed"}).encode())
            elif self.path == "/backup/manual/radarr_backup_locked.zip":
                state["http_downloads"] += 1
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.end_headers()
                self.wfile.write(http_zip_bytes)
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self) -> None:
            if self.path == "/api/v3/command":
                state["backups"].append(
                    {
                        "id": 99,
                        "name": "radarr_backup_locked.zip",
                        "path": "/backup/manual/radarr_backup_locked.zip",
                        "type": "manual",
                        "time": "2026-12-30T14:00:00Z",
                    }
                )
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"id": 9}).encode())
                return
            self.send_response(404)
            self.end_headers()

        def do_DELETE(self) -> None:
            self.send_response(200)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        profiles_json = tmp_path / "sv_perm.json"
        profiles_json.write_text(
            json.dumps(
                [
                    {
                        "profile_id": "radarr_perm",
                        "service_id": str(uuid4()),
                        "source_id": str(uuid4()),
                        "plugin_name": "radarr",
                        "display_name": "Radarr",
                        "tier": "other",
                        "version": "6.3.1",
                        "scope_summary": "Radarr native backup",
                        "servarr": {
                            "base_url": f"http://127.0.0.1:{srv.server_port}",
                            "api_prefix": "/api/v3",
                            "api_key_file": str(key_file),
                            "backup_dir": str(backup_dir),
                            "poll_interval_seconds": 0.05,
                        },
                    }
                ]
            ),
            encoding="utf-8",
        )
        prof = load_worker_profiles(profiles_json, worker_id="docker")[0]
        assert isinstance(prof, LocalExportProfile) and prof.export_to_file is not None
        out = tmp_path / "sv_out.zip"
        prof.export_to_file(out)
        assert state["http_downloads"] == 1
        assert out.is_file()
    finally:
        os.chmod(unreadable, 0o600)
        srv.shutdown()
        srv.server_close()
