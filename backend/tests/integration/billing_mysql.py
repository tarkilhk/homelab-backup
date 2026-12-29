"""MySQL 8.4.13 pilot for the disposable Invoice Ninja lab only.

The caller pins the container identity and enforces the private network, drained
application, command deadline and fatal stderr/exit status. Only the fixed audit
and temporary global fence use the lab administrator. No credentials leave it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from uuid import UUID

from app.primary.billing import validate_dump

Run = Callable[[tuple[str, ...], bytes], bytes]
_LIMIT = 64 * 1024 * 1024
_MYSQL = (
    "mysql --no-defaults --protocol=SOCKET --batch --raw --skip-column-names "
    "--binary-mode --local-infile=0 --default-character-set=utf8mb4"
)
_ADMIN = (
    "sh",
    "-ec",
    'export MYSQL_PWD="${MYSQL_ROOT_PASSWORD:?}"; exec ' + _MYSQL + " --user=root ninja",
)
_IMPORT = (
    "sh",
    "-ec",
    'export MYSQL_PWD="${MYSQL_PASSWORD:?}"; exec ' + _MYSQL + " --user=ninja ninja",
)
_DUMP = (
    "bash",
    "-eo",
    "pipefail",
    "-c",
    'export MYSQL_PWD="${MYSQL_PASSWORD:?}"; '
    "mysqldump --no-defaults --protocol=SOCKET --user=ninja --single-transaction --quick "
    "--default-character-set=utf8mb4 --hex-blob --no-tablespaces --set-gtid-purged=OFF "
    "--skip-add-drop-table --skip-add-locks --skip-disable-keys --skip-triggers "
    f"--comments --dump-date --skip-lock-tables ninja | head -c {_LIMIT + 1}",
)

# Limit the pilot to standalone, schema-scoped, transactional base tables.
# mysql:8.4.13.1 provisions the application account as 'ninja'@'%'.
_AUDIT = b"""
SELECT VERSION(), (
    @@GLOBAL.gtid_mode = 'OFF' AND @@performance_schema = 1
    AND NOT EXISTS (SELECT 1 FROM performance_schema.replication_connection_configuration)
    AND NOT EXISTS (SELECT 1 FROM performance_schema.threads
        WHERE TYPE = 'FOREGROUND' AND PROCESSLIST_ID <> CONNECTION_ID()
        AND PROCESSLIST_USER IS NOT NULL AND PROCESSLIST_USER <> 'event_scheduler')
    AND NOT EXISTS (SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA = 'ninja'
        AND (TABLE_TYPE <> 'BASE TABLE' OR ENGINE IS NULL OR ENGINE <> 'InnoDB'))
    AND NOT EXISTS (SELECT 1 FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = 'ninja')
    AND NOT EXISTS (SELECT 1 FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA = 'ninja')
    AND NOT EXISTS (SELECT 1 FROM information_schema.EVENTS WHERE EVENT_SCHEMA = 'ninja')
    AND NOT EXISTS (SELECT 1 FROM information_schema.USER_PRIVILEGES
        WHERE GRANTEE = '''ninja''@''%''' AND PRIVILEGE_TYPE <> 'USAGE')
    AND NOT EXISTS (SELECT 1 FROM information_schema.SCHEMA_PRIVILEGES
        WHERE GRANTEE = '''ninja''@''%''' AND (TABLE_SCHEMA <> 'ninja' OR IS_GRANTABLE = 'YES'))
    AND (SELECT COUNT(*) FROM information_schema.SCHEMA_PRIVILEGES
        WHERE GRANTEE = '''ninja''@''%''' AND TABLE_SCHEMA = 'ninja'
        AND PRIVILEGE_TYPE IN ('SELECT','CREATE','INSERT','REFERENCES')) = 4
);
SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = 'ninja';
"""
_STATE = b"""
SELECT @@GLOBAL.server_uuid, @@GLOBAL.read_only, @@GLOBAL.super_read_only,
       COALESCE(UNIX_TIMESTAMP(SET_TIME),0)
FROM performance_schema.variables_info WHERE VARIABLE_NAME='super_read_only';
"""


def _state(run: Run, *, locked: bool | None) -> tuple[UUID, bytes]:
    identity, read_only, super_read_only, stamp = run(_ADMIN, _STATE).strip().split(b"\t")
    expected = b"1" if locked else b"0"
    if locked is not None and (
        read_only != expected or super_read_only != expected or (locked and float(stamp) <= 0)
    ):
        raise ValueError("Unexpected lab writer state")
    return UUID(identity.decode("ascii")), stamp


def _tables(run: Run) -> set[bytes]:
    result = run(_ADMIN, _AUDIT).splitlines()
    if not result or result[0] != b"8.4.13\t1":
        raise ValueError("Unsupported server, writers, grants or objects")
    tables = set(result[1:])
    if any(not re.fullmatch(rb"[A-Za-z0-9_]+", name) for name in tables):
        raise ValueError("Unsupported lab table name")
    return tables


def probe(run: Run) -> None:
    version = run(("mysqldump", "--no-defaults", "--version"), b"")
    if not re.search(rb"\b8\.4\.13\b", version) or not _tables(run):
        raise ValueError("Expected matching dump client and populated schema")


@contextmanager
def barrier(run: Run) -> Iterator[None]:
    """Enclose the entire database and file cut. Never unlock a pre-fenced server."""
    probe(run)
    server, _ = _state(run, locked=False)
    try:
        run(_ADMIN, b"SET GLOBAL super_read_only=ON;")
        fence = _state(run, locked=True)
        if server != fence[0]:
            raise ValueError("Source server changed")
        yield
        if _state(run, locked=True) != fence:
            raise ValueError("Write fence changed during capture")
    finally:
        if _state(run, locked=None)[0] != server:
            raise ValueError("Refusing to resume a different server")
        # Clearing read_only also clears super_read_only in MySQL 8.4.
        run(_ADMIN, b"SET GLOBAL read_only=OFF;")
        if _state(run, locked=False)[0] != server:
            raise ValueError("Source resume unconfirmed")


def writable_identity(run: Run) -> UUID:
    return _state(run, locked=False)[0]


def dump(run: Run) -> bytes:
    fence = _state(run, locked=True)
    expected = _tables(run)
    data = run(_DUMP, b"")
    if validate_dump(data) != expected or _state(run, locked=True) != fence:
        raise ValueError("Inconsistent lab database capture")
    return data


def restore(run: Run, data: bytes) -> None:
    """Load verified kit bytes as the schema user in an isolated, empty destination."""
    expected = validate_dump(data)
    server, _ = _state(run, locked=False)
    if _tables(run):
        raise ValueError("Destination is not empty")
    if run(_IMPORT, data) or _tables(run) != expected or _state(run, locked=False)[0] != server:
        raise ValueError("Restored schema not confirmed")
