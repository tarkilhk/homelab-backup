"""Database configuration and session management.

SQLite location is fixed to the container path `/app/db`.
The filename is hardcoded to `homelab_backup.db`.

Mount whatever host directory you prefer to `/app/db` via Docker Compose.
If `/app/db` is not accessible at runtime, the backend logs an error and stops.
"""

import logging
import os
import sqlite3
from pathlib import Path
from typing import Generator

from sqlalchemy import create_engine, event, insert, inspect
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.schema import CreateTable

# Resolve DB location (no DATABASE_URL support). Always use /app/db inside the container
DEFAULT_DB_FILENAME = "homelab_backup.db"
DB_DIR = Path("/app/db")
SCHEMA_VERSION = 6
BUSY_TIMEOUT_MS = 2000

logger = logging.getLogger(__name__)

logger.info("DB path init | using fixed dir=/app/db cwd=%s", Path.cwd())


def _ensure_dir(path: Path) -> tuple[bool, str]:
    try:
        if not path.exists():
            logger.warning(
                "DB dir does not exist: %s. Attempting to create and fall back to default", path
            )
        path.mkdir(parents=True, exist_ok=True)
        if not os.access(path, os.W_OK):
            return False, "directory not writable"
        return True, ""
    except Exception as exc:  # pragma: no cover - safety net
        return False, str(exc)


def _build_sqlite_url(db_dir: Path) -> str:
    db_file = db_dir / DEFAULT_DB_FILENAME
    logger.info("DB file path: %s", db_file)
    # `sqlite:///` + absolute path results in four slashes (sqlite:////...) which SQLAlchemy expects
    return f"sqlite:///{db_file.resolve()}"


def _resolve_sql_echo() -> bool | str:
    """Resolve SQL echo flag from environment.

    Supports the following values for `LOG_SQL_ECHO`:
    - "" (unset or empty): returns False (no SQL echo)
    - truthy ("1", "true", "yes", "on"): returns True (INFO-level statements)
    - "debug": returns "debug" (DEBUG-level with parameter values)
    Any other value defaults to False.
    """
    raw = os.getenv("LOG_SQL_ECHO", "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("debug", "2", "verbose"):
        return "debug"
    return False


_engine: Engine | None = None
SessionLocal: sessionmaker[Session] | None = None


class Base(DeclarativeBase):
    """Typed declarative base shared by all ORM models."""


def _configure_sqlite(db: sqlite3.Connection, _record: object, _proxy: object) -> None:
    # These pragmas are per connection. Reset them even when reusing a pooled handle.
    db.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    db.execute("PRAGMA foreign_keys=ON")
    if db.execute("PRAGMA foreign_keys").fetchone() != (1,):
        raise RuntimeError("SQLite foreign keys must be enabled")


def get_engine() -> Engine:
    """Create the SQLAlchemy engine lazily.

    Ensures `/app/db` exists and is writable. If not, logs an error and exits.
    """
    global _engine, SessionLocal
    if _engine is not None:
        return _engine

    ok, reason = _ensure_dir(DB_DIR)
    if not ok:
        logger.error("Database directory '/app/db' is not usable: %s", reason)
        raise SystemExit(1)

    logger.info("DB path resolved | using_dir=%s", DB_DIR)
    sqlite_url = _build_sqlite_url(DB_DIR)
    logger.info("SQLite URL: %s", sqlite_url)

    engine = create_engine(
        sqlite_url,
        connect_args={"check_same_thread": False},  # Required for SQLite
        pool_timeout=BUSY_TIMEOUT_MS / 1000,
        echo=False,
        hide_parameters=True,
    )

    event.listen(engine, "checkout", _configure_sqlite)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    _engine = engine
    return engine


def get_session() -> Generator[Session, None, None]:
    """Get database session."""
    # Ensure engine and session factory are initialized
    if SessionLocal is None:
        get_engine()
        assert SessionLocal is not None
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _create_database(conn: Connection) -> None:
    from app.models import MaintenanceJob, Settings

    Base.metadata.create_all(bind=conn)
    conn.execute(insert(Settings).values(id=1))
    conn.execute(
        insert(MaintenanceJob),
        [
            dict(
                key="retention_cleanup_nightly",
                job_type="retention_cleanup",
                name="Nightly Retention Cleanup",
                schedule_cron="0 3 * * *",
                enabled=True,
                visible_in_ui=True,
            ),
            dict(
                key="retention_cleanup_manual",
                job_type="retention_cleanup",
                name="Manual Retention Cleanup",
                schedule_cron="0 0 1 1 *",
                enabled=False,
                visible_in_ui=False,
            ),
        ],
    )


def _check_foreign_keys(conn: Connection) -> None:
    if conn.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
        raise RuntimeError("Database has foreign-key violations; migration refused")


def _upgrade_to_v6(conn: Connection) -> None:
    """Upgrade the complete, unversioned 001–005 schema only.

    SQLite cannot alter an FK action in place. Only rebuild the two leaf
    tables, keeping enforcement on and copying all original columns by name.
    """
    additions = {
        "jobs": {"archived_at"},
        "targets": {"archived_at"},
        "target_runs": {"held", "expired_at", "proven_at", "generation_id", "deletion_intent"},
    }
    inspector = inspect(conn)
    if set(inspector.get_table_names()) != set(Base.metadata.tables):
        raise RuntimeError("Unexpected tables in unversioned database")
    for name, table in Base.metadata.tables.items():
        existing = {column["name"] for column in inspector.get_columns(name)}
        if existing != set(table.columns.keys()) - additions.get(name, set()):
            raise RuntimeError(f"Unexpected columns in unversioned table {name}")
        # An unexpected edge pointing at a rebuilt table could cascade on DROP.
        for fk in inspector.get_foreign_keys(name):
            if fk["referred_table"] in {"target_runs", "maintenance_runs"}:
                raise RuntimeError("Unexpected foreign key referencing a history table")

    conn.exec_driver_sql("ALTER TABLE jobs ADD COLUMN archived_at DATETIME")
    conn.exec_driver_sql("ALTER TABLE targets ADD COLUMN archived_at DATETIME")
    for name in ("target_runs", "maintenance_runs"):
        table = Base.metadata.tables[name]
        columns = ", ".join(c["name"] for c in inspector.get_columns(name))
        # Renaming keeps indexes and triggers on the old table. Preserve
        # explicit indexes and refuse unrecognized behavior or constraints.
        indexes: list[str] = []
        for kind, sql in conn.exec_driver_sql(
            "SELECT type, sql FROM sqlite_schema WHERE tbl_name=? AND type IN ('trigger','index')",
            (name,),
        ):
            if kind == "trigger" or sql is None:
                raise RuntimeError(f"Unexpected trigger or implicit index on {name}")
            indexes.append(sql)
        conn.exec_driver_sql(f"ALTER TABLE {name} RENAME TO {name}_v5")
        conn.execute(CreateTable(table))
        conn.exec_driver_sql(f"INSERT INTO {name} ({columns}) SELECT {columns} FROM {name}_v5")
        conn.exec_driver_sql(f"DROP TABLE {name}_v5")
        for sql in indexes:
            conn.exec_driver_sql(sql)


def _verify_history_schema(conn: Connection) -> None:
    """A version stamp or a clean foreign_key_check alone cannot prove enforcement."""
    triggers = set(
        conn.exec_driver_sql("SELECT name FROM sqlite_schema WHERE type='trigger'").scalars()
    )
    for name in ("runs", "target_runs", "maintenance_runs"):
        table = Base.metadata.tables[name]
        expected = {
            (fk.parent.name, fk.column.table.name, fk.column.name, fk.ondelete or "NO ACTION")
            for fk in table.foreign_keys
        }
        actual = {
            (row[3], row[2], row[4], row[6])
            for row in conn.exec_driver_sql(f"PRAGMA foreign_key_list({name})")
        }
        if actual != expected or f"{name}_fixed_owner" not in triggers:
            raise RuntimeError(f"Missing history protections for {name}")


def _protect_history(conn: Connection) -> None:
    # Restore runs can have NULL job_id. An existing link must never be
    # nulled or changed, including by removing a run from an ORM collection.
    for table, keys in (
        ("runs", ("job_id",)),
        ("target_runs", ("run_id", "target_id")),
        ("maintenance_runs", ("maintenance_job_id",)),
    ):
        changed = " OR ".join(f"OLD.{key} IS NOT NEW.{key}" for key in keys)
        conn.exec_driver_sql(
            f"CREATE TRIGGER {table}_fixed_owner BEFORE UPDATE OF {', '.join(keys)} ON {table} "
            f"WHEN {changed} BEGIN SELECT RAISE(ABORT, 'History owner is immutable'); END"
        )


def init_db() -> None:
    """Install or upgrade SQLite atomically, without replaying historical SQL."""
    import app.models  # noqa: F401 - populate Base.metadata

    with get_engine().begin() as conn:
        # Python SQLite's legacy transaction mode skips BEGIN for DDL. Take
        # the writer lock explicitly before checking the schema or changing it.
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        version = conn.exec_driver_sql("PRAGMA user_version").scalar_one()
        if version not in (0, SCHEMA_VERSION):
            raise RuntimeError(f"Unsupported database version {version}")
        _check_foreign_keys(conn)
        if version == SCHEMA_VERSION:
            _verify_history_schema(conn)
            return
        if inspect(conn).get_table_names():
            _upgrade_to_v6(conn)
        else:
            _create_database(conn)
        _protect_history(conn)
        _verify_history_schema(conn)
        _check_foreign_keys(conn)
        conn.exec_driver_sql(f"PRAGMA user_version={SCHEMA_VERSION}")


def drop_all_tables() -> None:  # pragma: no cover - utility, run manually only
    """Dangerous helper to drop all tables.

    Not called anywhere by the application. Use only during development or
    via explicit operator action.
    """
    eng = get_engine()
    Base.metadata.drop_all(bind=eng)
    logger.warning("All database tables dropped.")


def bootstrap_db() -> None:
    """Bootstrap database with initial data if needed."""
    from sqlalchemy.orm import Session

    if SessionLocal is None:
        get_engine()
        assert SessionLocal is not None
    db = SessionLocal()
    try:
        # Check if we have any targets
        from app.models import Target

        target_count = db.query(Target).count()
        if target_count == 0:
            logger.info("Database is empty. Ready for initial data.")
        else:
            logger.info("Database contains %s targets.", target_count)
    finally:
        db.close()
