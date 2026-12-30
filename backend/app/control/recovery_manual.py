"""Self-documenting plain-text restore manual (RECOVERY.txt) embedded in every snapshot."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

CaptureKind = Literal[
    "mysql",
    "postgres",
    "sqlite",
    "directories",
    "export_path",
    "billing",
    "servarr",
    "bazarr",
    "jellyfin",
    "pihole",
    "termix",
]

RECOVERY_MANUAL_MEMBER = "RECOVERY.txt"
RECOVERY_MANUAL_LIMIT = 65536


@dataclass(frozen=True)
class DirectorySpec:
    """One read-only directory archived under `files/<label>/`."""

    label: str
    container_path: str
    host_path: str | None = None
    excludes: tuple[str, ...] = ()


@dataclass(frozen=True)
class SqliteDatabaseSpec:
    """One SQLite database archived under `databases/<label>.sqlite` (multi-DB profiles)."""

    label: str
    container_path: str
    host_path: str | None = None


@dataclass(frozen=True)
class RecoverySpec:
    """Non-secret metadata used to generate and verify RECOVERY.txt inside each snapshot."""

    capture_kind: CaptureKind
    service_id: str
    profile_id: str
    display_name: str
    worker_id: str
    version: str
    scope_summary: str
    exclusions_summary: str = ""
    recovery_note: str = ""
    # Non-secret database descriptors (never store passwords here).
    db_host: str | None = None
    db_port: int | None = None
    db_name: str | None = None
    db_user: str | None = None
    db_format: str = "sql"  # "sql" | "custom" | "sqlite"
    sqlite_container_path: str | None = None
    sqlite_host_path: str | None = None
    sqlite_databases: tuple[SqliteDatabaseSpec, ...] = field(default_factory=tuple)
    native_host_path: str | None = None
    directories: tuple[DirectorySpec, ...] = field(default_factory=tuple)


def _native_zip_filename(spec: RecoverySpec) -> str:
    if spec.capture_kind == "pihole":
        return f"{spec.profile_id}-teleporter.zip"
    if spec.capture_kind == "jellyfin":
        return f"{spec.profile_id}-jellyfin-backup.zip"
    return f"{spec.profile_id}-backup.zip"


def expected_archive_entries(spec: RecoverySpec) -> tuple[str, ...]:
    """Return the key top-level entries that must be documented in RECOVERY.txt."""
    entries: list[str] = []
    if spec.capture_kind == "mysql":
        entries.append("database.sql")
    elif spec.capture_kind == "postgres":
        entries.append("database.dump" if spec.db_format == "custom" else "database.sql")
    elif spec.capture_kind == "sqlite":
        if spec.sqlite_databases:
            for db in spec.sqlite_databases:
                entries.append(f"databases/{db.label}.sqlite")
        else:
            entries.append("database.sqlite")
    elif spec.capture_kind == "billing":
        entries.extend(("data/database.sql", "data/private.bin", "data/public.bin"))
    elif spec.capture_kind in {"servarr", "bazarr", "jellyfin", "pihole"}:
        entries.append(_native_zip_filename(spec))
    elif spec.capture_kind == "termix":
        entries.extend(("termix/.env", "termix/db.sqlite.encrypted"))
    for d in spec.directories:
        entries.append(f"files/{d.label}/")
    return tuple(entries)


def render_recovery_manual(
    spec: RecoverySpec,
    *,
    cut_time: datetime,
    archive_member: str = "data/export",
) -> bytes:
    """Render a self-contained, human-readable RECOVERY.txt manual for one snapshot."""
    lines: list[str] = [
        f"HOMELAB BACKUP RECOVERY MANUAL — {spec.display_name}",
        "=" * 72,
        f"Service:        {spec.display_name} ({spec.profile_id})",
        f"Service UUID:   {spec.service_id}",
        f"Worker host:    {spec.worker_id}",
        f"App version:    {spec.version}",
        f"Capture type:   {spec.capture_kind}",
        f"Captured UTC:   {cut_time.strftime('%Y-%m-%dT%H:%M:%SZ')}",
        f"Snapshot tags:  {spec.profile_id}, service={spec.service_id}",
        "",
        "HOW TO EXTRACT FROM RESTIC (NO HOMELAB-BACKUP SERVER NEEDED)",
        "-" * 72,
        "1. List snapshots for this service:",
        f"     restic -r <repo-path> snapshots --tag {spec.profile_id}",
        "2. Restore the latest snapshot to an empty temporary folder:",
        f"     restic -r <repo-path> restore latest --tag {spec.profile_id} --target ./recovered",
        "",
        "WHAT IS INSIDE THIS BACKUP",
        "-" * 72,
        f"Scope: {spec.scope_summary}",
    ]

    if spec.capture_kind in {"mysql", "postgres", "sqlite", "directories", "termix"}:
        lines.append(f"Archive file: {archive_member} (standard gzip-compressed tar archive)")
        if spec.capture_kind == "mysql":
            lines.append(
                f"  - database.sql        MySQL/MariaDB SQL dump of `{spec.db_name}` "
                f"(host {spec.db_host}:{spec.db_port or 3306}, user `{spec.db_user}`)"
            )
        elif spec.capture_kind == "postgres":
            if spec.db_format == "custom":
                lines.append(
                    f"  - database.dump       PostgreSQL custom-format dump (`pg_dump -Fc`) "
                    f"of `{spec.db_name}` (host {spec.db_host}:{spec.db_port or 5432}, user `{spec.db_user}`)"
                )
            else:
                lines.append(
                    f"  - database.sql        PostgreSQL SQL dump (`pg_dump`) "
                    f"of `{spec.db_name}` (host {spec.db_host}:{spec.db_port or 5432}, user `{spec.db_user}`)"
                )
        elif spec.capture_kind == "sqlite":
            if spec.sqlite_databases:
                for db in spec.sqlite_databases:
                    target_hint = db.host_path or db.container_path
                    lines.append(
                        f"  - databases/{db.label}.sqlite  Consistent online SQLite snapshot "
                        f"(origin: {target_hint})"
                    )
            else:
                target_hint = spec.sqlite_host_path or spec.sqlite_container_path or "<app-db-path>"
                lines.append(
                    f"  - database.sqlite     Consistent online SQLite snapshot (origin: {target_hint})"
                )
        elif spec.capture_kind == "termix":
            target_hint = spec.native_host_path or "<termix-data-dir>"
            lines.extend(
                [
                    f"  - termix/.env                 Termix environment & DATABASE_KEY (origin: {target_hint}/.env)",
                    f"  - termix/db.sqlite.encrypted  AES-256-GCM authenticated & SQLite integrity-verified DB",
                    "  - termix/.opk/config.yml      Optional OPKSSH config (when present)",
                ]
            )
        for d in spec.directories:
            dest_hint = d.host_path or d.container_path
            excl = f" [excluded: {', '.join(d.excludes)}]" if d.excludes else ""
            lines.append(f"  - files/{d.label}/  Directory copy (origin: {dest_hint}){excl}")
    elif spec.capture_kind == "servarr":
        zip_name = _native_zip_filename(spec)
        lines.extend(
            [
                f"Archive file: {archive_member} (official Servarr native ZIP backup; copy as {zip_name})",
                "  - config.xml          Application configuration and API key",
                "  - *.db                Consistent SQLite database snapshotted by the app (integrity-verified)",
            ]
        )
    elif spec.capture_kind == "bazarr":
        zip_name = _native_zip_filename(spec)
        lines.extend(
            [
                f"Archive file: {archive_member} (official Bazarr native ZIP backup; copy as {zip_name})",
                "  - config.yaml         Bazarr configuration",
                "  - bazarr.db           Consistent SQLite database snapshotted by Bazarr (integrity-verified)",
            ]
        )
    elif spec.capture_kind == "jellyfin":
        zip_name = _native_zip_filename(spec)
        lines.extend(
            [
                f"Archive file: {archive_member} (official Jellyfin 10.11+ native ZIP backup; copy as {zip_name})",
                "  - manifest.json       Jellyfin backup metadata and ServerVersion",
                "  - database/*          Consistent Jellyfin database export (SQLite or JSON tables, verified)",
            ]
        )
    elif spec.capture_kind == "pihole":
        zip_name = _native_zip_filename(spec)
        lines.extend(
            [
                f"Archive file: {archive_member} (official Pi-hole v6 Teleporter ZIP archive; copy as {zip_name})",
                "  - etc/pihole/pihole.toml  Pi-hole v6 configuration",
                "  - etc/pihole/gravity.db   Blocklists, adlists, domains, clients, and groups",
            ]
        )
    elif spec.capture_kind == "billing":
        lines.extend(
            [
                "Archive layout (composite Invoice Ninja billing snapshot):",
                "  - data/database.sql   Consistent MySQL dump of the Invoice Ninja database",
                "  - data/private.bin    Encrypted storage/app document stream",
                "  - data/public.bin     Public logo stream",
                "  - data/inventory.json File inventory and SHA-256 checksums",
            ]
        )
    else:
        lines.append(f"Archive file: {archive_member} (service export payload)")

    lines.extend(
        [
            "",
            "EXCLUDED FROM THIS BACKUP",
            "-" * 72,
            spec.exclusions_summary or "None declared.",
            "",
            "EXTRA KEYS / SECRETS NEEDED FOR RECOVERY",
            "-" * 72,
            spec.recovery_note
            or "Requires only the restic repository password for this worker host.",
            "",
            "STEP-BY-STEP RESTORE MANUAL",
            "-" * 72,
            "Always test extraction and restore into a disposable folder or test container",
            "before touching any running production service.",
            "",
        ]
    )

    step = 1
    if spec.capture_kind in {"mysql", "postgres", "sqlite", "directories", "termix"}:
        lines.extend(
            [
                f"{step}. Unpack the archive from the restored snapshot directory:",
                f"     mkdir -p ./unpacked && tar -xzf {archive_member} -C ./unpacked",
            ]
        )
        step += 1

    if spec.capture_kind == "mysql":
        lines.extend(
            [
                f"{step}. Stop the application container, start a clean MySQL/MariaDB instance, and import the dump:",
                f"     mysql -h {spec.db_host or '<mysql-host>'} -P {spec.db_port or 3306} "
                f"-u {spec.db_user or '<db-user>'} -p {spec.db_name or '<db-name>'} < ./unpacked/database.sql",
            ]
        )
        step += 1
    elif spec.capture_kind == "postgres":
        if spec.db_format == "custom":
            lines.extend(
                [
                    f"{step}. Stop the application container, create an empty target database, and restore:",
                    f"     pg_restore --no-owner --no-privileges -h {spec.db_host or '<pg-host>'} "
                    f"-p {spec.db_port or 5432} -U {spec.db_user or '<pg-user>'} "
                    f"-d {spec.db_name or '<db-name>'} ./unpacked/database.dump",
                ]
            )
        else:
            lines.extend(
                [
                    f"{step}. Stop the application container, create an empty target database, and import:",
                    f"     psql -v ON_ERROR_STOP=1 -h {spec.db_host or '<pg-host>'} "
                    f"-p {spec.db_port or 5432} -U {spec.db_user or '<pg-user>'} "
                    f"-d {spec.db_name or '<db-name>'} < ./unpacked/database.sql",
                ]
            )
        step += 1
    elif spec.capture_kind == "sqlite":
        if spec.sqlite_databases:
            lines.append(f"{step}. Verify SQLite database integrity before restoring:")
            for db in spec.sqlite_databases:
                lines.append(
                    f"     sqlite3 ./unpacked/databases/{db.label}.sqlite 'PRAGMA integrity_check;'"
                )
            lines.append(
                f"{step + 1}. Stop the application container, remove stale WAL/SHM files, and copy each DB back:"
            )
            for db in spec.sqlite_databases:
                target_db = db.host_path or db.container_path
                lines.append(
                    f"     rm -f {target_db}-wal {target_db}-shm && cp ./unpacked/databases/{db.label}.sqlite {target_db}"
                )
            step += 2
        else:
            target_db = (
                spec.sqlite_host_path or spec.sqlite_container_path or "<target-sqlite-path>"
            )
            lines.extend(
                [
                    f"{step}. Verify SQLite database integrity before restoring:",
                    "     sqlite3 ./unpacked/database.sqlite 'PRAGMA integrity_check;'",
                    f"{step + 1}. Stop the application container, remove stale WAL/SHM files, and copy the DB back:",
                    f"     rm -f {target_db}-wal {target_db}-shm && cp ./unpacked/database.sqlite {target_db}",
                ]
            )
            step += 2
    elif spec.capture_kind == "servarr":
        zip_name = _native_zip_filename(spec)
        dest = spec.native_host_path or "<servarr-config-dir>"
        lines.extend(
            [
                f"{step}. Copy and verify the native ZIP archive:",
                f"     cp {archive_member} ./{zip_name} && unzip -t ./{zip_name}",
                f"{step + 1}. Preferred restore (via Web UI): open {spec.display_name} -> System -> Backup -> Restore Backup -> upload ./{zip_name}.",
                f"{step + 2}. Offline fallback (stop container first, clear stale DB WAL/SHM, and unpack into config dir):",
                f"     mkdir -p ./unpacked && unzip -q ./{zip_name} -d ./unpacked",
                f"     rm -f {dest}/*.db-wal {dest}/*.db-shm && cp -a ./unpacked/. {dest}/",
            ]
        )
        step += 3
    elif spec.capture_kind == "bazarr":
        zip_name = _native_zip_filename(spec)
        dest = spec.native_host_path or "<bazarr-config-dir>"
        lines.extend(
            [
                f"{step}. Copy and verify the native Bazarr ZIP archive:",
                f"     cp {archive_member} ./{zip_name} && unzip -t ./{zip_name}",
                f"{step + 1}. Preferred restore (via Web UI): copy ./{zip_name} into {dest}/backup/ and restore via Bazarr -> System -> Backups -> Restore.",
                f"{step + 2}. Offline fallback (stop container first, unpack, and restore config + DB):",
                f"     mkdir -p ./unpacked && unzip -q ./{zip_name} -d ./unpacked",
                f"     rm -f {dest}/db/bazarr.db-wal {dest}/db/bazarr.db-shm && cp ./unpacked/bazarr.db {dest}/db/bazarr.db && cp ./unpacked/config.yaml {dest}/config/config.yaml",
            ]
        )
        step += 3
    elif spec.capture_kind == "jellyfin":
        zip_name = _native_zip_filename(spec)
        dest = spec.native_host_path or "<jellyfin-backups-dir>"
        lines.extend(
            [
                f"{step}. Copy and verify the native Jellyfin ZIP archive:",
                f"     cp {archive_member} ./{zip_name} && unzip -t ./{zip_name}",
                f"{step + 1}. Copy ./{zip_name} into Jellyfin's backup directory and restore via Dashboard -> Backups -> Restore:",
                f"     mkdir -p {dest} && cp ./{zip_name} {dest}/{zip_name}",
            ]
        )
        step += 2
    elif spec.capture_kind == "pihole":
        zip_name = _native_zip_filename(spec)
        lines.extend(
            [
                f"{step}. Copy and verify the Pi-hole Teleporter ZIP archive:",
                f"     cp {archive_member} ./{zip_name} && unzip -t ./{zip_name}",
                f"{step + 1}. Import ./{zip_name} via Pi-hole Web UI -> Settings -> Teleporter -> Restore (or POST /api/teleporter).",
            ]
        )
        step += 2
    elif spec.capture_kind == "termix":
        dest = spec.native_host_path or "<termix-data-dir>"
        lines.extend(
            [
                f"{step}. Stop Termix and restore the verified encrypted database and .env key:",
                f"     mkdir -p {dest} && cp -a ./unpacked/termix/. {dest}/",
            ]
        )
        step += 1
    elif spec.capture_kind == "billing":
        lines.extend(
            [
                f"{step}. Extract using the offline reader image (see docs/OFFLINE-KIT.md) or load data/database.sql into MySQL.",
                f"{step + 1}. Restore storage/app and public/logo assets with matching ownership and APP_KEY.",
            ]
        )
        step += 2
    elif spec.capture_kind == "export_path":
        lines.extend(
            [
                f"{step}. Inspect or unpack {archive_member} according to the service's native import procedure:",
                f"     file {archive_member} && ls -lh {archive_member}",
            ]
        )
        step += 1

    if spec.directories:
        lines.append(f"{step}. Restore each archived directory back to its destination:")
        for d in spec.directories:
            dest = d.host_path or d.container_path
            lines.append(f"     mkdir -p {dest} && cp -a ./unpacked/files/{d.label}/. {dest}/")
        step += 1

    lines.extend(
        [
            f"{step}. Verify ownership/permissions, ensure required app secrets/keys match, start the service, and confirm application health.",
            "",
        ]
    )
    return "\n".join(lines).encode("utf-8")


def verify_recovery_manual(
    raw: bytes,
    *,
    expected: bytes,
    spec: RecoverySpec,
    forbidden_secrets: tuple[str, ...] = (),
) -> None:
    """Verify readback RECOVERY.txt matches the generated manual, has required sections, and leaks no secrets."""
    if not raw or len(raw) > RECOVERY_MANUAL_LIMIT:
        raise ValueError("RECOVERY.txt is empty or oversized")
    if raw != expected:
        raise ValueError("RECOVERY.txt readback mismatch")
    text = raw.decode("utf-8")
    for required in (
        "HOW TO EXTRACT FROM RESTIC",
        "WHAT IS INSIDE THIS BACKUP",
        "STEP-BY-STEP RESTORE MANUAL",
        spec.profile_id,
        spec.service_id,
        spec.version,
        f"--tag {spec.profile_id}",
    ):
        if required not in text:
            raise ValueError(f"RECOVERY.txt missing required section or identifier: {required}")
    for entry in expected_archive_entries(spec):
        if entry not in text:
            raise ValueError(f"RECOVERY.txt missing archive member documentation: {entry}")
    for secret in forbidden_secrets:
        if secret and len(secret) >= 4 and secret in text:
            raise ValueError("RECOVERY.txt leaked secret material")
