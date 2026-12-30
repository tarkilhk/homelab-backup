"""Executable verification of per-snapshot RECOVERY.txt manuals and all 4 capture primitives.

Ensures every backup embeds a self-documenting RECOVERY.txt manual, tags snapshots with
both the stable `service=<uuid>` tag and human-readable `<profile_id>` tag, verifies
RECOVERY.txt on readback, and that the exact restore commands in RECOVERY.txt actually
work when executed against restored snapshots.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.control.cli import load_worker_profiles
from app.control.recovery_manual import (
    RECOVERY_MANUAL_MEMBER,
    DirectorySpec,
    RecoverySpec,
    render_recovery_manual,
    verify_recovery_manual,
)
from app.control.schemas import ServiceCreateRequest
from app.control.server import create_server_app
from app.control.worker import LocalExportProfile, LocalWorker
from app.primary.restic import Store
from tests.rest_server_lab import AppendOnlyRestServer

PUBLIC_ORIGIN = "https://backup-pilot.test"


def _extract_command(manual_text: str, prefix: str) -> str:
    for line in manual_text.splitlines():
        stripped = line.strip()
        if stripped.startswith(prefix):
            return stripped
    raise AssertionError(
        f"Expected command starting with {prefix!r} in RECOVERY.txt:\n{manual_text}"
    )


def test_verify_recovery_manual_rejects_leaked_secrets_and_tampering() -> None:
    spec = RecoverySpec(
        capture_kind="mysql",
        service_id="994c25c3-a5d9-4e82-b92a-b61e5dedab90",
        profile_id="invoiceninja_billing",
        display_name="Invoice Ninja",
        worker_id="docker",
        version="5.14.1",
        scope_summary="MySQL dump and storage files",
        db_host="invoiceninja-mysql",
        db_port=3306,
        db_name="ninja",
        db_user="ninja",
        directories=(
            DirectorySpec(
                label="storage_app",
                container_path="/sources/invoiceninja/storage/app",
                host_path="/docker-apps/invoiceninja/storage/app",
            ),
        ),
    )
    rendered = render_recovery_manual(
        spec, cut_time=datetime(2026, 12, 30, 2, 30, tzinfo=timezone.utc)
    )
    verify_recovery_manual(
        rendered,
        expected=rendered,
        spec=spec,
        forbidden_secrets=("my-super-secret-token",),
    )

    with pytest.raises(ValueError, match="mismatch"):
        verify_recovery_manual(rendered + b"\ntampered", expected=rendered, spec=spec)

    # Simulate an accidental secret appearing in recovery_note.
    leaky_spec = RecoverySpec(
        **{**spec.__dict__, "recovery_note": "accidentally includes my-super-secret-token"}
    )
    leaky_bytes = render_recovery_manual(
        leaky_spec, cut_time=datetime(2026, 12, 30, 2, 30, tzinfo=timezone.utc)
    )
    with pytest.raises(ValueError, match="leaked secret"):
        verify_recovery_manual(
            leaky_bytes,
            expected=leaky_bytes,
            spec=leaky_spec,
            forbidden_secrets=("my-super-secret-token",),
        )


def test_all_four_capture_primitives_execute_recovery_manual_instructions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise mysql, postgres, sqlite, and directories primitives and execute RECOVERY.txt steps."""
    # 1. Prepare realistic disposable source data for all 4 primitives.
    db_secret = "DbPass!99SecretValue"
    pg_secret = "PgPass!88SecretValue"
    mysql_secret_file = tmp_path / "mysql.env"
    mysql_secret_file.write_text(f"MYSQL_PASSWORD={db_secret}\n", encoding="utf-8")
    pg_secret_file = tmp_path / "pg.pw"
    pg_secret_file.write_text(pg_secret + "\n", encoding="utf-8")

    # Live SQLite database in WAL mode with real data.
    vw_db = tmp_path / "vaultwarden" / "db.sqlite3"
    vw_db.parent.mkdir(parents=True)
    with sqlite3.connect(str(vw_db)) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("CREATE TABLE ciphers (id INTEGER PRIMARY KEY, name TEXT NOT NULL);")
        conn.execute("INSERT INTO ciphers (name) VALUES ('Bank Login'), ('SSH Key');")
        conn.commit()
    vw_att = tmp_path / "vaultwarden" / "attachments"
    vw_att.mkdir()
    (vw_att / "cert.pem").write_bytes(b"FAKE-CERT-BYTES-001")

    # MySQL directories (with excluded files to verify exclusion filtering).
    in_logo = tmp_path / "invoiceninja" / "logo"
    in_logo.mkdir(parents=True)
    (in_logo / "brand.svg").write_text("<svg>Brand</svg>", encoding="utf-8")
    (in_logo / "debug.log").write_text("should-be-excluded", encoding="utf-8")

    # Postgres directories (Paperless / Bitwarden style).
    pg_media = tmp_path / "paperless" / "media"
    pg_media.mkdir(parents=True)
    (pg_media / "doc-42.pdf").write_bytes(b"%PDF-1.7-tax-return")

    # Directories-only service (e.g. Radarr native backups + custom slug).
    radarr_dir = tmp_path / "radarr_backups"
    radarr_dir.mkdir()
    (radarr_dir / "radarr_backup_v7.zip").write_bytes(b"PK\x03\x04RADARR-ZIP")
    cache_dir = radarr_dir / "cache"
    cache_dir.mkdir()
    (cache_dir / "temp.bin").write_bytes(b"skip-me")

    # Disposable restore destinations (simulating host paths documented in RECOVERY.txt).
    restore_root = tmp_path / "host_restore_targets"
    restore_root.mkdir()
    target_in_logo = restore_root / "invoiceninja_logo"
    target_pg_media = restore_root / "paperless_media"
    target_vw_db = restore_root / "vaultwarden_db.sqlite3"
    target_vw_att = restore_root / "vaultwarden_att"
    target_radarr = restore_root / "radarr_backups"

    svc_mysql = uuid4()
    svc_pg = uuid4()
    svc_sqlite = uuid4()
    svc_dirs = uuid4()

    profiles_json = tmp_path / "profiles.json"
    profiles_json.write_text(
        json.dumps(
            [
                {
                    "profile_id": "invoiceninja_billing",
                    "service_id": str(svc_mysql),
                    "source_id": str(uuid4()),
                    "plugin_name": "invoiceninja_composite",
                    "display_name": "Invoice Ninja",
                    "tier": "work",
                    "version": "5.14.1",
                    "scope_summary": "MySQL DB and logos",
                    "exclusions_summary": "Debug logs",
                    "recovery_note": "Requires original APP_KEY",
                    "mysql": {
                        "host": "invoiceninja-mysql",
                        "port": 3306,
                        "database": "ninja",
                        "user": "ninja",
                        "password_file": str(mysql_secret_file),
                        "password_key": "MYSQL_PASSWORD",
                    },
                    "directories": {
                        "public_logo": {
                            "path": str(in_logo),
                            "host_path": str(target_in_logo),
                            "excludes": ["*.log"],
                        }
                    },
                },
                {
                    "profile_id": "paperless_docs",
                    "service_id": str(svc_pg),
                    "source_id": str(uuid4()),
                    "plugin_name": "paperless_ngx",
                    "display_name": "Paperless-ngx",
                    "tier": "work",
                    "version": "3.6.3",
                    "scope_summary": "PostgreSQL DB and media originals",
                    "exclusions_summary": "Redis cache",
                    "recovery_note": "Requires PAPERLESS_SECRET_KEY",
                    "postgres": {
                        "host": "postgres",
                        "port": 5432,
                        "database": "paperless",
                        "user": "paperless",
                        "password_file": str(pg_secret_file),
                        "format": "sql",
                    },
                    "directories": {
                        "media": {
                            "path": str(pg_media),
                            "host_path": str(target_pg_media),
                        }
                    },
                },
                {
                    "profile_id": "vaultwarden_nas",
                    "service_id": str(svc_sqlite),
                    "source_id": str(uuid4()),
                    "plugin_name": "vaultwarden",
                    "display_name": "Vaultwarden",
                    "tier": "work",
                    "version": "1.37.5",
                    "scope_summary": "Online SQLite snapshot and attachments",
                    "exclusions_summary": "Icon cache",
                    "recovery_note": "Requires master password and RSA key",
                    "sqlite": {
                        "path": str(vw_db),
                        "host_path": str(target_vw_db),
                    },
                    "directories": {
                        "attachments": {
                            "path": str(vw_att),
                            "host_path": str(target_vw_att),
                        }
                    },
                },
                {
                    "profile_id": "radarr_movies",
                    "service_id": str(svc_dirs),
                    "source_id": str(uuid4()),
                    "plugin_name": "radarr",
                    "display_name": "Radarr",
                    "tier": "other",
                    "version": "7.0.3",
                    "scope_summary": "Radarr manual backup zips",
                    "exclusions_summary": "Cache directory",
                    "directories": {
                        "backups": {
                            "path": str(radarr_dir),
                            "host_path": str(target_radarr),
                            "excludes": ["cache"],
                        }
                    },
                },
            ]
        ),
        encoding="utf-8",
    )

    loaded = load_worker_profiles(profiles_json, worker_id="docker")
    assert len(loaded) == 4

    # Mock only external mysql/mysqldump and psql/pg_dump binaries; sqlite, tar, and restic are 100% real.
    real_run = subprocess.run

    def fake_db_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        prog = Path(str(cmd[0])).name
        if prog == "mysql":
            assert kwargs["env"]["MYSQL_PWD"] == db_secret
            return subprocess.CompletedProcess(cmd, 0, stdout=b"1\n", stderr=b"")
        if prog == "mysqldump":
            assert "--column-statistics=0" in cmd
            assert kwargs["env"]["MYSQL_PWD"] == db_secret
            kwargs["stdout"].write(
                b"-- MySQL dump\nCREATE TABLE invoices (id INT);\nINSERT INTO invoices VALUES (101);\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
        if prog == "psql":
            assert kwargs["env"]["PGPASSWORD"] == pg_secret
            return subprocess.CompletedProcess(cmd, 0, stdout=b"1\n", stderr=b"")
        if prog == "pg_dump":
            assert kwargs["env"]["PGPASSWORD"] == pg_secret
            kwargs["stdout"].write(
                b"-- PostgreSQL dump\nCREATE TABLE documents (id INT);\nINSERT INTO documents VALUES (42);\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_db_run)

    # Probe all 4 profiles first.
    for prof in loaded:
        assert isinstance(prof, LocalExportProfile)
        assert prof.check() is True, f"Probe failed for {prof.profile.profile_id}"

    binary_env = os.getenv("HB_RESTIC_BINARY")
    if not binary_env:
        # Still verify streaming export_to_file + RECOVERY.txt execution without restic on minimal CI.
        for prof in loaded:
            assert isinstance(prof, LocalExportProfile)
            assert prof.export_to_file is not None and prof.recovery_spec is not None
            snap_dir = tmp_path / f"offline_{prof.profile.profile_id}"
            (snap_dir / "data").mkdir(parents=True)
            prof.export_to_file(snap_dir / "data" / "export")
            manual_bytes = render_recovery_manual(
                prof.recovery_spec, cut_time=datetime.now(timezone.utc)
            )
            verify_recovery_manual(
                manual_bytes,
                expected=manual_bytes,
                spec=prof.recovery_spec,
                forbidden_secrets=(db_secret, pg_secret),
            )
            manual_text = manual_bytes.decode("utf-8")
            unpack_cmd = _extract_command(manual_text, "mkdir -p ./unpacked && tar -xzf")
            real_run(["/bin/sh", "-ec", unpack_cmd], cwd=snap_dir, check=True)
            for line in manual_text.splitlines():
                stripped = line.strip()
                if stripped.startswith("mkdir -p ") and "&& cp -a ./unpacked/files/" in stripped:
                    real_run(["/bin/sh", "-ec", stripped], cwd=snap_dir, check=True)
        # Verify restored files & SQLite integrity from executing RECOVERY.txt commands!
        assert (target_in_logo / "brand.svg").read_text() == "<svg>Brand</svg>"
        assert not (target_in_logo / "debug.log").exists()
        assert (target_pg_media / "doc-42.pdf").read_bytes() == b"%PDF-1.7-tax-return"
        assert (target_vw_att / "cert.pem").read_bytes() == b"FAKE-CERT-BYTES-001"
        assert (target_radarr / "radarr_backup_v7.zip").read_bytes() == b"PK\x03\x04RADARR-ZIP"
        assert not (target_radarr / "cache").exists()
        with sqlite3.connect(
            str(tmp_path / "offline_vaultwarden_nas/unpacked/database.sqlite")
        ) as c:
            assert c.execute("PRAGMA integrity_check;").fetchone() == ("ok",)
            rows = [r[0] for r in c.execute("SELECT name FROM ciphers ORDER BY id;").fetchall()]
            assert rows == ["Bank Login", "SSH Key"]
        return

    # Full end-to-end restic + HTTPS append-only rest-server verification when HB_RESTIC_BINARY is set!
    binary = Path(binary_env)
    proxy_tok = "recovery-proxy-secret"
    worker_tok = "recovery-docker-worker-token"
    proxy_file = tmp_path / "proxy.token"
    workers_file = tmp_path / "worker_tokens.json"
    proxy_file.write_text(proxy_tok, encoding="ascii")
    workers_file.write_text(json.dumps({"docker": worker_tok}), encoding="utf-8")
    monkeypatch.setenv("HB_PROXY_TOKEN_FILE", str(proxy_file))
    monkeypatch.setenv("HB_WORKER_TOKENS_FILE", str(workers_file))
    monkeypatch.setenv("HB_PUBLIC_ORIGIN", PUBLIC_ORIGIN)

    rest = AppendOnlyRestServer(tmp_path / "rest", users={"docker": "rest-pass-123"})
    rest.start()
    try:
        pw = tmp_path / "docker.repo.pw"
        pw.write_text("repo-encryption-pass-456", encoding="ascii")
        os.chmod(pw, 0o600)
        creds = tmp_path / "docker.rest.creds"
        creds.write_text("docker:rest-pass-123\n", encoding="ascii")
        os.chmod(creds, 0o600)

        store = Store.initialize(
            rest.repo_url("docker"),
            pw,
            binary,
            cacert=rest.ca_cert,
            credentials_file=creds,
        )
        app = create_server_app(tmp_path / "control.db")
        app.state.catalog.register_expected_worker("docker", "Docker VM")
        client = TestClient(app, base_url=PUBLIC_ORIGIN)

        worker = LocalWorker(
            worker_id="docker",
            state_dir=tmp_path / "worker_state",
            scratch_dir=tmp_path / "scratch",
            scratch_marker=uuid4(),
            store=store,
            profiles=loaded,
            server_url=PUBLIC_ORIGIN,
            token=worker_tok,
            http_client=client,
        )
        worker.sync_once(execute_requests=False)
        for prof in loaded:
            app.state.catalog.create_service(
                ServiceCreateRequest(
                    worker_id="docker",
                    profile_id=prof.profile.profile_id,
                    schedule_cron="0 2 * * *",
                    enabled=True,
                )
            )
        worker.sync_once(execute_requests=False)

        # Back up all 4 services (and take a 2nd backup of radarr_movies to test native restic forget).
        for prof in loaded:
            res = worker.run_backup(str(prof.profile.service_id), trigger="manual")
            assert res["status"] == "verified", (prof.profile.profile_id, res)
        res2 = worker.run_backup(str(svc_dirs), trigger="manual")
        assert res2["status"] == "verified", res2
        worker.sync_once(execute_requests=False)
    finally:
        rest.stop()

    repo_dir = rest.local_repo_path("docker")

    # Verify native restic forget --tag service=<uuid> --group-by tags --keep-last 1 works with human-readable tags!
    forget_out = real_run(
        [
            str(binary),
            "--no-cache",
            "-r",
            str(repo_dir),
            "-p",
            str(pw),
            "forget",
            "--tag",
            f"service={svc_dirs}",
            "--group-by",
            "tags",
            "--keep-last",
            "1",
            "--json",
        ],
        capture_output=True,
        check=True,
        text=True,
    )
    forget_groups = json.loads(forget_out.stdout)
    assert len(forget_groups) == 1
    assert len(forget_groups[0]["keep"]) == 1
    assert len(forget_groups[0]["remove"]) == 1

    # Now restore EVERY service using ONLY the human-readable tag from RECOVERY.txt (zero catalog!)
    # and ACTUALLY EXECUTE the restore instructions inside RECOVERY.txt!
    for prof in loaded:
        pid = prof.profile.profile_id
        restored_dir = tmp_path / f"restored_{pid}"
        restored_dir.mkdir()
        real_run(
            [
                str(binary),
                "--no-cache",
                "-r",
                str(repo_dir),
                "-p",
                str(pw),
                "restore",
                "latest",
                "--tag",
                pid,
                "--target",
                str(restored_dir),
            ],
            check=True,
            capture_output=True,
        )
        manual_file = restored_dir / RECOVERY_MANUAL_MEMBER
        assert manual_file.is_file()
        manual_text = manual_file.read_text(encoding="utf-8")
        # Ensure zero secrets leaked into RECOVERY.txt!
        for secret in (
            db_secret,
            pg_secret,
            worker_tok,
            "rest-pass-123",
            "repo-encryption-pass-456",
        ):
            assert secret not in manual_text

        # Execute the exact archive unpack command from RECOVERY.txt!
        unpack_cmd = _extract_command(manual_text, "mkdir -p ./unpacked && tar -xzf")
        real_run(["/bin/sh", "-ec", unpack_cmd], cwd=restored_dir, check=True)

        # Execute every directory restore command from RECOVERY.txt!
        for line in manual_text.splitlines():
            stripped = line.strip()
            if stripped.startswith("mkdir -p ") and "&& cp -a ./unpacked/files/" in stripped:
                real_run(["/bin/sh", "-ec", stripped], cwd=restored_dir, check=True)

        # Execute SQLite DB copy command from RECOVERY.txt and verify rows!
        if pid == "vaultwarden_nas":
            copy_cmd = _extract_command(manual_text, "rm -f ")
            real_run(["/bin/sh", "-ec", copy_cmd], cwd=restored_dir, check=True)
            with sqlite3.connect(str(target_vw_db)) as conn:
                assert conn.execute("PRAGMA integrity_check;").fetchone() == ("ok",)
                rows = [
                    r[0] for r in conn.execute("SELECT name FROM ciphers ORDER BY id;").fetchall()
                ]
                assert rows == ["Bank Login", "SSH Key"]
        elif pid == "invoiceninja_billing":
            assert _extract_command(manual_text, "mysql -h invoiceninja-mysql")
            assert (
                "INSERT INTO invoices VALUES (101);"
                in (restored_dir / "unpacked/database.sql").read_text()
            )
        elif pid == "paperless_docs":
            assert _extract_command(manual_text, "psql -v ON_ERROR_STOP=1 -h postgres")
            assert (
                "INSERT INTO documents VALUES (42);"
                in (restored_dir / "unpacked/database.sql").read_text()
            )

    # Confirm all restored host directories have exact expected files and NO excluded files!
    assert (target_in_logo / "brand.svg").read_text() == "<svg>Brand</svg>"
    assert not (target_in_logo / "debug.log").exists()
    assert (target_pg_media / "doc-42.pdf").read_bytes() == b"%PDF-1.7-tax-return"
    assert (target_vw_att / "cert.pem").read_bytes() == b"FAKE-CERT-BYTES-001"
    assert (target_radarr / "radarr_backup_v7.zip").read_bytes() == b"PK\x03\x04RADARR-ZIP"
    assert not (target_radarr / "cache").exists()


def test_worker_rejects_corrupted_recovery_manual_readback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If RECOVERY.txt is missing or corrupted on readback, the backup MUST fail."""
    from tests.test_control_m1 import MemoryStore

    class TamperingManualStore(MemoryStore):
        def read(self, snapshot_id: str, member: str, limit: int) -> bytes:
            data = super().read(snapshot_id, member, limit)
            if member == RECOVERY_MANUAL_MEMBER:
                return b"CORRUPTED MANUAL"
            return data

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "data.txt").write_text("hello", encoding="utf-8")
    svc_id = uuid4()
    profiles_json = tmp_path / "profiles.json"
    profiles_json.write_text(
        json.dumps(
            [
                {
                    "profile_id": "test_dirs",
                    "service_id": str(svc_id),
                    "source_id": str(uuid4()),
                    "plugin_name": "radarr",
                    "display_name": "Test Dirs",
                    "version": "1.0.0",
                    "scope_summary": "Files",
                    "directories": {"files": str(src_dir)},
                }
            ]
        ),
        encoding="utf-8",
    )
    loaded = load_worker_profiles(profiles_json, worker_id="docker")
    store = TamperingManualStore()
    worker = LocalWorker(
        worker_id="docker",
        state_dir=tmp_path / "state",
        scratch_dir=tmp_path / "scratch",
        scratch_marker=uuid4(),
        store=store,
        profiles=loaded,
        server_url=PUBLIC_ORIGIN,
        token="tok",
    )
    res = worker.run_backup(str(svc_id), trigger="manual")
    assert res["status"] == "failed"


def test_readonly_wal_sqlite_and_stale_scratch_cleanup(tmp_path: Path) -> None:
    """SQLite WAL databases on read-only bind mounts still probe and back up cleanly."""
    import tarfile

    ro_dir = tmp_path / "ro_gitea"
    ro_dir.mkdir()
    db_file = ro_dir / "gitea.db"
    conn = sqlite3.connect(str(db_file))
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("CREATE TABLE repos (id INTEGER PRIMARY KEY, name TEXT);")
        conn.execute("INSERT INTO repos (name) VALUES ('homelab-infra');")
        conn.commit()
    finally:
        conn.close()
    # Remove -shm if present and make the directory + files read-only (simulating Docker :ro bind).
    shm_file = Path(f"{db_file}-shm")
    if shm_file.exists():
        shm_file.unlink()
    for p in ro_dir.iterdir():
        os.chmod(p, 0o444)
    os.chmod(ro_dir, 0o555)

    try:
        profiles_json = tmp_path / "profiles.json"
        profiles_json.write_text(
            json.dumps(
                [
                    {
                        "profile_id": "gitea_ro",
                        "service_id": str(uuid4()),
                        "source_id": str(uuid4()),
                        "plugin_name": "gitea",
                        "display_name": "Gitea RO",
                        "version": "28.5.0",
                        "scope_summary": "Gitea SQLite on :ro mount",
                        "sqlite": {
                            "path": str(db_file),
                            "host_path": "/docker-apps/gitea/gitea.db",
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
        assert prof.export_to_file is not None
        out_tar = tmp_path / "gitea_ro.tar.gz"
        prof.export_to_file(out_tar)
        extract_dir = tmp_path / "extracted"
        extract_dir.mkdir()
        with tarfile.open(out_tar, "r:gz") as tar:
            tar.extractall(extract_dir, filter="data")
        with sqlite3.connect(str(extract_dir / "database.sqlite")) as restored:
            assert restored.execute("PRAGMA integrity_check;").fetchone() == ("ok",)
            assert restored.execute("SELECT name FROM repos;").fetchall() == [("homelab-infra",)]
    finally:
        os.chmod(ro_dir, 0o755)
        for p in ro_dir.iterdir():
            os.chmod(p, 0o644)

    # Verify stale streaming temp files/dirs in scratch_dir are reclaimed on worker init.
    from tests.test_control_m1 import MemoryStore

    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    stale_file = scratch / ".stream-deadbeef.tmp"
    stale_file.write_bytes(b"abandoned")
    stale_dir = scratch / ".sqlite-abandoned"
    stale_dir.mkdir()
    (stale_dir / "leftover").write_bytes(b"x")
    LocalWorker(
        worker_id="docker",
        state_dir=tmp_path / "wstate",
        scratch_dir=scratch,
        scratch_marker=uuid4(),
        store=MemoryStore(),
        profiles=[],
        server_url=PUBLIC_ORIGIN,
        token="tok",
    )
    assert not stale_file.exists()
    assert not stale_dir.exists()


def test_dedicated_sync_thread_survives_slow_backup_and_pre_upload_error_is_capture_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Verify heartbeats never starve during slow captures and mysqldump errors are capture_failed."""
    import threading
    import time

    from tests.test_control_m1 import MemoryStore

    # 1. Pre-upload mysqldump failure must report capture_failed (NOT publication_uncertain)
    #    and log sanitized stderr with password redacted!
    secret = "UltraSecretDbPass!77"
    pw_file = tmp_path / "mysql.pw"
    pw_file.write_text(secret + "\n", encoding="utf-8")
    svc_fail = uuid4()
    profiles_json = tmp_path / "fail_profiles.json"
    profiles_json.write_text(
        json.dumps(
            [
                {
                    "profile_id": "monica_fail",
                    "service_id": str(svc_fail),
                    "source_id": str(uuid4()),
                    "plugin_name": "monica",
                    "display_name": "Monica",
                    "version": "4.1.2",
                    "scope_summary": "Monica DB",
                    "mysql": {
                        "host": "monica-mariadb",
                        "port": 3306,
                        "database": "monica",
                        "user": "monica",
                        "password_file": str(pw_file),
                    },
                }
            ]
        ),
        encoding="utf-8",
    )
    loaded_fail = load_worker_profiles(profiles_json, worker_id="docker")

    def fake_fail_run(
        cmd: list[str], *args: Any, **kwargs: Any
    ) -> subprocess.CompletedProcess[Any]:
        prog = Path(str(cmd[0])).name
        if prog == "mysql":
            return subprocess.CompletedProcess(cmd, 0, stdout=b"1\n", stderr=b"")
        return subprocess.CompletedProcess(
            cmd,
            2,
            stdout=b"",
            stderr=f"mysqldump: Unknown table COLUMN_STATISTICS using {secret}".encode(),
        )

    monkeypatch.setattr(subprocess, "run", fake_fail_run)
    worker_fail = LocalWorker(
        worker_id="docker",
        state_dir=tmp_path / "fail_state",
        scratch_dir=tmp_path / "fail_scratch",
        scratch_marker=uuid4(),
        store=MemoryStore(),
        profiles=loaded_fail,
        server_url=PUBLIC_ORIGIN,
        token="tok",
    )
    with caplog.at_level("WARNING"):
        res = worker_fail.run_backup(str(svc_fail), trigger="manual")
    assert res["status"] == "failed"
    assert res["error_code"] == "capture_failed"
    assert "Unknown table COLUMN_STATISTICS" in caplog.text
    assert secret not in caplog.text

    # 2. Dedicated sync/heartbeat thread continues firing while a slow backup holds _scratch_lock.
    slow_started = threading.Event()
    release_slow = threading.Event()
    sync_ticks: list[float] = []

    src_dir = tmp_path / "slow_src"
    src_dir.mkdir()
    (src_dir / "f.txt").write_text("ok", encoding="utf-8")
    svc_slow = uuid4()
    slow_json = tmp_path / "slow_profiles.json"
    slow_json.write_text(
        json.dumps(
            [
                {
                    "profile_id": "slow_svc",
                    "service_id": str(svc_slow),
                    "source_id": str(uuid4()),
                    "plugin_name": "hindsight",
                    "display_name": "Slow Svc",
                    "version": "1.0.0",
                    "scope_summary": "Slow backup",
                    "directories": {"d": str(src_dir)},
                }
            ]
        ),
        encoding="utf-8",
    )
    loaded_slow = load_worker_profiles(slow_json, worker_id="docker")
    orig_export = loaded_slow[0].export_to_file
    assert isinstance(loaded_slow[0], LocalExportProfile) and orig_export is not None

    def slow_export(dst: Path) -> None:
        slow_started.set()
        release_slow.wait(timeout=5.0)
        orig_export(dst)

    slow_prof = LocalExportProfile(
        profile=loaded_slow[0].profile,
        source=loaded_slow[0].source,
        export_to_file=slow_export,
        check=lambda: True,
        recovery_spec=loaded_slow[0].recovery_spec,
    )
    worker_slow = LocalWorker(
        worker_id="docker",
        state_dir=tmp_path / "slow_state",
        scratch_dir=tmp_path / "slow_scratch",
        scratch_marker=uuid4(),
        store=MemoryStore(),
        profiles=[slow_prof],
        server_url=PUBLIC_ORIGIN,
        token="tok",
    )

    def fake_sync_round() -> list[Any]:
        sync_ticks.append(time.monotonic())
        return []

    monkeypatch.setattr(worker_slow, "_sync_round", fake_sync_round)
    worker_slow.start_scheduler(sync_interval_seconds=0.05)
    try:
        from app.control.schemas import WorkerPendingRequest

        # Enqueue a slow backup request on the dedicated request queue.
        worker_slow._enqueue_request(
            WorkerPendingRequest(
                attempt_id=uuid4(),
                service_id=svc_slow,
                profile_id="slow_svc",
                kind="backup",
                requested_at=datetime.now(timezone.utc).isoformat(),
                expires_at=datetime.now(timezone.utc).isoformat(),
            )
        )
        assert slow_started.wait(timeout=3.0)
        ticks_before = len(sync_ticks)
        time.sleep(0.25)
        ticks_during = len(sync_ticks) - ticks_before
        assert ticks_during >= 2, f"Expected >=2 heartbeats during slow backup, got {ticks_during}"
    finally:
        release_slow.set()
        worker_slow.stop_scheduler()
