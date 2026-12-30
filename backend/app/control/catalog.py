"""SQLite catalog for the central service-first server (Workers, Services, Attempts)."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from app.core.notifier import send_failure_email

from .schemas import (
    DISPLAY_TIMEZONE,
    ActivityItemView,
    ActivityResponse,
    AttemptView,
    ReportedProfile,
    RestoreReceipt,
    ServiceCreateRequest,
    ServiceDetailResponse,
    ServicesOverviewResponse,
    ServiceStatusCode,
    ServiceSummaryView,
    ServiceUpdateRequest,
    SettingsOverviewResponse,
    UnscheduledProfileView,
    WorkerPendingRequest,
    WorkerScheduleDirective,
    WorkerStatus,
    WorkerSyncRequest,
    WorkerSyncResponse,
    WorkerView,
    format_utc,
    next_runs_utc,
    parse_utc,
    previous_run_utc,
    utc_now,
)

BUSY_TIMEOUT_MS = 2000
MANUAL_BACKUP_TTL = timedelta(minutes=15)
MANUAL_PROBE_TTL = timedelta(minutes=2)
RETENTION_NOTE = "Retention managed by homelab-infra"

_SAFE_ERROR_MESSAGES: dict[str, str] = {
    "worker_restarted": "Interrupted by worker restart.",
    "probe_failed": "Could not verify source or storage access on this worker.",
    "publication_uncertain": "Backup upload requires reconciliation before retrying.",
    "capture_failed": "Backup capture or verification failed on this worker.",
    "storage_refused": "Storage refused the last upload. Check storage access, then retry.",
    "request_expired": "Worker did not pick up the request before it expired.",
}


def _safe_attempt_message(kind: str, status: str, error_code: str | None) -> str:
    if status == "verified":
        return (
            "Connection and storage checks passed."
            if kind == "probe"
            else "Verified by worker readback."
        )
    if status == "running":
        return (
            "Checking source and storage access."
            if kind == "probe"
            else "Capturing and verifying backup."
        )
    if error_code and error_code in _SAFE_ERROR_MESSAGES:
        return _SAFE_ERROR_MESSAGES[error_code]
    return (
        "Connection test failed on this worker."
        if kind == "probe"
        else "Backup failed on this worker. Check worker logs and storage access."
    )


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS catalog_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    catalog_id TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workers (
    worker_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    expected INTEGER NOT NULL DEFAULT 1,
    last_seen_at TEXT,
    applied_revision INTEGER NOT NULL DEFAULT 0,
    reported_profiles_json TEXT NOT NULL DEFAULT '[]',
    reported_catalog_id TEXT,
    catalog_mismatch INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS services (
    service_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    worker_id TEXT NOT NULL REFERENCES workers(worker_id) ON DELETE RESTRICT,
    profile_id TEXT NOT NULL,
    plugin_name TEXT NOT NULL,
    name TEXT NOT NULL,
    tier TEXT NOT NULL CHECK (tier IN ('work', 'other')),
    scope_summary TEXT NOT NULL,
    exclusions_summary TEXT NOT NULL DEFAULT '',
    recovery_note TEXT NOT NULL DEFAULT '',
    schedule_cron TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    labels_json TEXT NOT NULL DEFAULT '[]',
    desired_revision INTEGER NOT NULL DEFAULT 0,
    applied_revision INTEGER NOT NULL DEFAULT 0,
    profile_missing INTEGER NOT NULL DEFAULT 0,
    retention_note TEXT NOT NULL DEFAULT 'Retention managed by homelab-infra',
    retention_policy_url TEXT,
    monitoring_url TEXT,
    archived_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (worker_id, profile_id)
);

CREATE TABLE IF NOT EXISTS attempts (
    attempt_id TEXT PRIMARY KEY,
    service_id TEXT NOT NULL REFERENCES services(service_id) ON DELETE RESTRICT,
    worker_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('backup', 'probe')),
    trigger TEXT NOT NULL CHECK (trigger IN ('scheduled', 'manual')),
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'verified', 'failed', 'expired')),
    requested_at TEXT NOT NULL,
    expires_at TEXT,
    started_at TEXT,
    cut_time TEXT,
    finished_at TEXT,
    verified_at TEXT,
    source_version TEXT,
    repository_id TEXT,
    snapshot_id TEXT,
    manifest_digest TEXT,
    capture_id TEXT,
    bytes_total INTEGER,
    restore_tested_at TEXT,
    restore_drill_id TEXT,
    error_code TEXT,
    message TEXT,
    notified_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_attempts_service_time
    ON attempts (service_id, requested_at DESC);

CREATE TRIGGER IF NOT EXISTS attempts_fixed_owner
BEFORE UPDATE OF service_id, worker_id ON attempts
WHEN OLD.service_id IS NOT NEW.service_id OR OLD.worker_id IS NOT NEW.worker_id
BEGIN
    SELECT RAISE(ABORT, 'Attempt owner is immutable');
END;
"""


class CatalogConflict(ValueError):
    """HTTP 409 conflict (duplicate ownership, offline worker, catalog mismatch)."""


class CatalogValidationError(ValueError):
    """HTTP 422 validation error (unknown profile or invalid input)."""


class CatalogNotFound(LookupError):
    """HTTP 404 resource not found."""


class ReceiptMismatchError(ValueError):
    """Restore drill receipt does not match a verified backup in the catalog."""


class ServerCatalog:
    """Central catalog holding desired schedules, worker inventory, and reported attempts."""

    def __init__(
        self,
        db_path: Path,
        *,
        worker_offline_seconds: int = 90,
        clock: Callable[[], datetime] = utc_now,
        failure_notifier: Callable[[str, str], None] = send_failure_email,
    ) -> None:
        self.db_path = db_path
        self.worker_offline_seconds = worker_offline_seconds
        self._clock = clock
        self._failure_notifier = failure_notifier
        self._init_lock = threading.Lock()
        self._initialized = False

    def _ensure_init(self) -> None:
        if self._initialized:
            return
        with self._init_lock:
            if not self._initialized:
                self._init_db()
                self._initialized = True

    @contextmanager
    def _connect(self, *, write: bool = False, _init: bool = False) -> Iterator[sqlite3.Connection]:
        if not _init:
            self._ensure_init()
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=BUSY_TIMEOUT_MS / 1000.0,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
            conn.execute("PRAGMA foreign_keys=ON")
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            if write:
                conn.execute("COMMIT")
        except BaseException:
            if write and conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect(write=True, _init=True) as conn:
            existing_tables = {
                str(r[0])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
            allowed = {"catalog_meta", "workers", "services", "attempts"}
            if existing_tables and not existing_tables.issubset(allowed):
                raise RuntimeError(
                    "Refusing to initialize control catalog in an unrelated database"
                )
            conn.executescript(_SCHEMA_SQL)
            # executescript commits implicitly; ensure meta row exists atomically.
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT catalog_id FROM catalog_meta WHERE id = 1").fetchone()
            if row is None:
                now = format_utc(self._clock())
                conn.execute(
                    "INSERT INTO catalog_meta (id, catalog_id, revision, created_at) "
                    "VALUES (1, ?, 0, ?)",
                    (str(uuid4()), now),
                )

    def catalog_id(self) -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT catalog_id FROM catalog_meta WHERE id = 1").fetchone()
            assert row is not None
            return str(row["catalog_id"])

    def register_expected_worker(self, worker_id: str, display_name: str) -> None:
        with self._connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO workers (worker_id, display_name, expected)
                VALUES (?, ?, 1)
                ON CONFLICT(worker_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    expected = 1
                """,
                (worker_id, display_name),
            )

    def _worker_status(self, row: sqlite3.Row, now: datetime) -> WorkerStatus:
        if row["catalog_mismatch"]:
            return "catalog_mismatch"
        seen = parse_utc(row["last_seen_at"])
        if seen is None:
            return "never_reported"
        if (now - seen).total_seconds() > self.worker_offline_seconds:
            return "offline"
        return "online"

    def _expire_queued(self, conn: sqlite3.Connection, now_iso: str) -> None:
        conn.execute(
            """
            UPDATE attempts
            SET status = 'expired',
                finished_at = ?,
                error_code = 'request_expired',
                message = 'Worker did not pick up the request before it expired.'
            WHERE status = 'queued' AND expires_at IS NOT NULL AND expires_at <= ?
            """,
            (now_iso, now_iso),
        )

    def worker_sync(self, worker_id: str, req: WorkerSyncRequest) -> WorkerSyncResponse:
        response, notifications = self.worker_sync_with_notifications(worker_id, req)
        for subject, body in notifications:
            try:
                self._failure_notifier(subject, body)
            except Exception:
                pass
        return response

    def worker_sync_with_notifications(
        self, worker_id: str, req: WorkerSyncRequest
    ) -> tuple[WorkerSyncResponse, list[tuple[str, str]]]:
        now = self._clock()
        now_iso = format_utc(now)
        assert now_iso is not None

        with self._connect(write=True) as conn:
            self._expire_queued(conn, now_iso)
            meta = conn.execute(
                "SELECT catalog_id, revision FROM catalog_meta WHERE id = 1"
            ).fetchone()
            assert meta is not None
            server_catalog_id = str(meta["catalog_id"])
            server_revision = int(meta["revision"])

            worker_row = conn.execute(
                "SELECT * FROM workers WHERE worker_id = ?", (worker_id,)
            ).fetchone()
            if worker_row is None:
                conn.execute(
                    "INSERT INTO workers (worker_id, display_name, expected) VALUES (?, ?, 0)",
                    (worker_id, worker_id),
                )

            profiles_json = json.dumps(
                [p.model_dump(mode="json") for p in req.profiles], sort_keys=True
            )
            mismatch = (
                req.catalog_id is not None and str(req.catalog_id) != server_catalog_id
            ) or req.applied_revision > server_revision

            if mismatch:
                conn.execute(
                    """
                    UPDATE workers
                    SET last_seen_at = ?,
                        applied_revision = ?,
                        reported_profiles_json = ?,
                        reported_catalog_id = ?,
                        catalog_mismatch = 1
                    WHERE worker_id = ?
                    """,
                    (
                        now_iso,
                        req.applied_revision,
                        profiles_json,
                        str(req.catalog_id) if req.catalog_id else None,
                        worker_id,
                    ),
                )
                return (
                    WorkerSyncResponse(
                        catalog_id=server_catalog_id,
                        catalog_status="mismatch",
                        revision=server_revision,
                        server_time=now_iso,
                        schedules=[],
                        requests=[],
                        acked_attempt_ids=[],
                    ),
                    [],
                )

            conn.execute(
                """
                UPDATE workers
                SET last_seen_at = ?,
                    applied_revision = ?,
                    reported_profiles_json = ?,
                    reported_catalog_id = ?,
                    catalog_mismatch = 0
                WHERE worker_id = ?
                """,
                (now_iso, req.applied_revision, profiles_json, server_catalog_id, worker_id),
            )

            # Update profile_missing flags and acknowledged schedule revisions for this worker.
            reported_profile_ids = {p.profile_id for p in req.profiles}
            service_rows = conn.execute(
                "SELECT * FROM services WHERE worker_id = ?", (worker_id,)
            ).fetchall()
            owned_service_ids = {str(r["service_id"]) for r in service_rows}

            for srow in service_rows:
                missing = 0 if srow["profile_id"] in reported_profile_ids else 1
                applied = int(srow["applied_revision"])
                desired = int(srow["desired_revision"])
                if req.applied_revision >= desired:
                    applied = desired
                conn.execute(
                    """
                    UPDATE services
                    SET profile_missing = ?, applied_revision = ?
                    WHERE service_id = ?
                    """,
                    (missing, applied, srow["service_id"]),
                )

            # Process reported attempts idempotently. Reject reports for services owned elsewhere.
            acked: list[str] = []
            notifications_to_send: list[tuple[str, str]] = []
            service_names = {str(r["service_id"]): str(r["name"]) for r in service_rows}
            worker_display = str(worker_row["display_name"]) if worker_row else worker_id
            for report in req.results:
                sid = str(report.service_id)
                if sid not in owned_service_ids:
                    raise CatalogConflict("Worker reported a service it does not own")
                aid = str(report.attempt_id)
                safe_msg = _safe_attempt_message(report.kind, report.status, report.error_code)
                is_terminal = report.status in {"verified", "failed"}
                existing = conn.execute(
                    """
                    SELECT attempt_id, service_id, worker_id, kind, status,
                           repository_id, snapshot_id, manifest_digest, notified_at
                    FROM attempts WHERE attempt_id = ?
                    """,
                    (aid,),
                ).fetchone()
                should_notify = False
                if existing is not None:
                    if (
                        str(existing["service_id"]) != sid
                        or str(existing["worker_id"]) != worker_id
                        or str(existing["kind"]) != report.kind
                    ):
                        raise CatalogConflict("Attempt ownership conflict")
                    if existing["status"] in {"verified", "failed"}:
                        if report.status == "running":
                            # Late running report after terminal completion: ignore and never ACK running.
                            continue
                        if existing["status"] != report.status or (
                            existing["status"] == "verified"
                            and report.kind == "backup"
                            and (
                                existing["repository_id"] != report.repository_id
                                or existing["snapshot_id"] != report.snapshot_id
                                or existing["manifest_digest"] != report.manifest_digest
                            )
                        ):
                            raise CatalogConflict("Conflicting terminal attempt report")
                        acked.append(aid)
                        continue
                    should_notify = (
                        report.kind == "backup"
                        and report.status == "failed"
                        and existing["notified_at"] is None
                    )
                    conn.execute(
                        """
                        UPDATE attempts
                        SET status = ?,
                            started_at = COALESCE(started_at, ?),
                            cut_time = COALESCE(?, cut_time),
                            finished_at = COALESCE(?, finished_at),
                            verified_at = COALESCE(?, verified_at),
                            source_version = COALESCE(?, source_version),
                            repository_id = COALESCE(?, repository_id),
                            snapshot_id = COALESCE(?, snapshot_id),
                            manifest_digest = COALESCE(?, manifest_digest),
                            capture_id = COALESCE(?, capture_id),
                            bytes_total = COALESCE(?, bytes_total),
                            error_code = ?,
                            message = ?,
                            notified_at = CASE WHEN ? THEN ? ELSE notified_at END
                        WHERE attempt_id = ?
                        """,
                        (
                            report.status,
                            format_utc(report.started_at),
                            format_utc(report.cut_time),
                            format_utc(report.finished_at),
                            format_utc(report.verified_at),
                            report.source_version,
                            report.repository_id,
                            report.snapshot_id,
                            report.manifest_digest,
                            str(report.capture_id) if report.capture_id else None,
                            report.bytes_total,
                            report.error_code,
                            safe_msg,
                            1 if should_notify else 0,
                            now_iso,
                            aid,
                        ),
                    )
                else:
                    should_notify = report.kind == "backup" and report.status == "failed"
                    conn.execute(
                        """
                        INSERT INTO attempts (
                            attempt_id, service_id, worker_id, kind, trigger, status,
                            requested_at, started_at, cut_time, finished_at, verified_at,
                            source_version, repository_id, snapshot_id, manifest_digest,
                            capture_id, bytes_total, error_code, message, notified_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            aid,
                            sid,
                            worker_id,
                            report.kind,
                            report.trigger,
                            report.status,
                            format_utc(report.started_at),
                            format_utc(report.started_at),
                            format_utc(report.cut_time),
                            format_utc(report.finished_at),
                            format_utc(report.verified_at),
                            report.source_version,
                            report.repository_id,
                            report.snapshot_id,
                            report.manifest_digest,
                            str(report.capture_id) if report.capture_id else None,
                            report.bytes_total,
                            report.error_code,
                            safe_msg,
                            now_iso if should_notify else None,
                        ),
                    )
                if should_notify:
                    svc_name = service_names.get(sid, sid)
                    notifications_to_send.append(
                        (
                            f"[Homelab Backup] Backup failed: {svc_name}",
                            f"Service: {svc_name}\nHost: {worker_display}\nAttempt: {aid}\nDetail: {safe_msg}\n",
                        )
                    )
                # Only acknowledge terminal reports so a delayed running ACK can never drop final state.
                if is_terminal:
                    acked.append(aid)

            # Stop resending archived services once their disable directive is acknowledged.
            directives = [
                WorkerScheduleDirective(
                    service_id=srow["service_id"],
                    profile_id=str(srow["profile_id"]),
                    schedule_cron=srow["schedule_cron"],
                    enabled=bool(srow["enabled"]),
                    revision=int(srow["desired_revision"]),
                )
                for srow in conn.execute(
                    """
                    SELECT service_id, profile_id, schedule_cron, enabled, desired_revision
                    FROM services
                    WHERE worker_id = ?
                      AND (archived_at IS NULL OR applied_revision < desired_revision)
                    ORDER BY service_id
                    """,
                    (worker_id,),
                ).fetchall()
            ]

            pending_rows = conn.execute(
                """
                SELECT a.attempt_id, a.service_id, s.profile_id, a.kind, a.requested_at, a.expires_at
                FROM attempts a
                JOIN services s ON s.service_id = a.service_id
                WHERE a.worker_id = ? AND a.status = 'queued' AND s.archived_at IS NULL
                ORDER BY a.requested_at ASC
                """,
                (worker_id,),
            ).fetchall()
            pending = [
                WorkerPendingRequest(
                    attempt_id=r["attempt_id"],
                    service_id=r["service_id"],
                    profile_id=str(r["profile_id"]),
                    kind=r["kind"],
                    requested_at=str(r["requested_at"]),
                    expires_at=str(r["expires_at"]),
                )
                for r in pending_rows
            ]

            response = WorkerSyncResponse(
                catalog_id=server_catalog_id,
                catalog_status="ok",
                revision=server_revision,
                server_time=now_iso,
                schedules=directives,
                requests=pending,
                acked_attempt_ids=acked,
            )

        return response, notifications_to_send

    def create_service(self, req: ServiceCreateRequest) -> ServiceSummaryView:
        now = self._clock()
        now_iso = format_utc(now)
        assert now_iso is not None

        with self._connect(write=True) as conn:
            worker = conn.execute(
                "SELECT * FROM workers WHERE worker_id = ?", (req.worker_id,)
            ).fetchone()
            if worker is None:
                raise CatalogValidationError("Unknown worker")
            if worker["catalog_mismatch"]:
                raise CatalogConflict(
                    "Worker is bound to a different catalog. Reconcile before editing schedules."
                )

            profiles = [
                ReportedProfile.model_validate(item)
                for item in json.loads(worker["reported_profiles_json"] or "[]")
            ]
            matched = next((p for p in profiles if p.profile_id == req.profile_id), None)
            if matched is None:
                raise CatalogValidationError("Profile is not reported by this worker")

            service_id = str(matched.service_id)
            existing_by_id = conn.execute(
                "SELECT worker_id FROM services WHERE service_id = ?", (service_id,)
            ).fetchone()
            if existing_by_id is not None:
                raise CatalogConflict("Service UUID already has an active owner")

            existing_pair = conn.execute(
                "SELECT service_id FROM services WHERE worker_id = ? AND profile_id = ?",
                (req.worker_id, req.profile_id),
            ).fetchone()
            if existing_pair is not None:
                raise CatalogConflict("This worker profile already has a service")

            new_rev = self._bump_revision(conn)
            conn.execute(
                """
                INSERT INTO services (
                    service_id, source_id, worker_id, profile_id, plugin_name,
                    name, tier, scope_summary, exclusions_summary, recovery_note,
                    schedule_cron, enabled, labels_json, desired_revision, applied_revision,
                    profile_missing, retention_note, retention_policy_url, monitoring_url,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?)
                """,
                (
                    service_id,
                    str(matched.source_id),
                    req.worker_id,
                    matched.profile_id,
                    matched.plugin_name,
                    req.name or matched.display_name,
                    req.tier or matched.tier,
                    matched.scope_summary,
                    matched.exclusions_summary,
                    matched.recovery_note,
                    req.schedule_cron,
                    1 if req.enabled else 0,
                    json.dumps(req.labels),
                    new_rev,
                    RETENTION_NOTE,
                    req.retention_policy_url,
                    req.monitoring_url,
                    now_iso,
                    now_iso,
                ),
            )
            return self._build_service_summary(conn, service_id, now)

    def update_service(self, service_id: str, req: ServiceUpdateRequest) -> ServiceSummaryView:
        now = self._clock()
        now_iso = format_utc(now)
        assert now_iso is not None

        with self._connect(write=True) as conn:
            row = conn.execute(
                "SELECT * FROM services WHERE service_id = ?", (service_id,)
            ).fetchone()
            if row is None:
                raise CatalogNotFound("Service not found")
            if row["archived_at"] is not None:
                raise CatalogConflict("Archived services are read-only and cannot be edited.")
            worker = conn.execute(
                "SELECT * FROM workers WHERE worker_id = ?", (row["worker_id"],)
            ).fetchone()
            assert worker is not None

            schedule_changed = (
                req.schedule_cron is not None and req.schedule_cron != row["schedule_cron"]
            ) or (req.enabled is not None and bool(req.enabled) != bool(row["enabled"]))

            if schedule_changed and worker["catalog_mismatch"]:
                raise CatalogConflict(
                    "Worker is bound to a different catalog. Reconcile before editing schedules."
                )

            name = req.name if req.name is not None else str(row["name"])
            tier = req.tier if req.tier is not None else str(row["tier"])
            schedule_cron = (
                req.schedule_cron if req.schedule_cron is not None else row["schedule_cron"]
            )
            enabled = (1 if req.enabled else 0) if req.enabled is not None else int(row["enabled"])
            labels_json = (
                json.dumps(req.labels) if req.labels is not None else str(row["labels_json"])
            )

            desired_revision = int(row["desired_revision"])
            if schedule_changed:
                # Label/name/tier edits never touch desired_revision or the worker schedule.
                desired_revision = self._bump_revision(conn)

            conn.execute(
                """
                UPDATE services
                SET name = ?, tier = ?, schedule_cron = ?, enabled = ?,
                    labels_json = ?, desired_revision = ?, updated_at = ?
                WHERE service_id = ?
                """,
                (
                    name,
                    tier,
                    schedule_cron,
                    enabled,
                    labels_json,
                    desired_revision,
                    now_iso,
                    service_id,
                ),
            )
            return self._build_service_summary(conn, service_id, now)

    def archive_service(self, service_id: str) -> ServiceSummaryView:
        """Archive a service: disable future runs while preserving all historical evidence."""
        now = self._clock()
        now_iso = format_utc(now)
        assert now_iso is not None

        with self._connect(write=True) as conn:
            row = conn.execute(
                "SELECT * FROM services WHERE service_id = ?", (service_id,)
            ).fetchone()
            if row is None:
                raise CatalogNotFound("Service not found")
            if row["archived_at"] is not None:
                return self._build_service_summary(conn, service_id, now)
            new_rev = self._bump_revision(conn)
            conn.execute(
                """
                UPDATE services
                SET enabled = 0,
                    archived_at = ?,
                    desired_revision = ?,
                    updated_at = ?
                WHERE service_id = ?
                """,
                (now_iso, new_rev, now_iso, service_id),
            )
            # Cancel any undelivered queued requests atomically so archived services never run them.
            conn.execute(
                """
                UPDATE attempts
                SET status = 'expired',
                    finished_at = ?,
                    error_code = 'request_expired',
                    message = 'Cancelled when service was archived.'
                WHERE service_id = ? AND status = 'queued'
                """,
                (now_iso, service_id),
            )
            return self._build_service_summary(conn, service_id, now)

    def enqueue_request(self, service_id: str, kind: str) -> AttemptView:
        now = self._clock()
        now_iso = format_utc(now)
        assert now_iso is not None

        with self._connect(write=True) as conn:
            self._expire_queued(conn, now_iso)
            row = conn.execute(
                "SELECT * FROM services WHERE service_id = ?", (service_id,)
            ).fetchone()
            if row is None:
                raise CatalogNotFound("Service not found")
            if row["archived_at"] is not None:
                raise CatalogConflict("Cannot run actions on an archived service.")
            worker = conn.execute(
                "SELECT * FROM workers WHERE worker_id = ?", (row["worker_id"],)
            ).fetchone()
            assert worker is not None

            w_status = self._worker_status(worker, now)
            if w_status == "catalog_mismatch":
                raise CatalogConflict(
                    "Worker is bound to a different catalog. Reconcile before running requests."
                )
            if w_status != "online":
                raise CatalogConflict(
                    "Worker is offline. Wait for it to reconnect before requesting this action."
                )
            if row["profile_missing"]:
                raise CatalogConflict("Approved profile is no longer reported by this worker.")

            active = conn.execute(
                """
                SELECT attempt_id FROM attempts
                WHERE service_id = ? AND kind = ? AND status IN ('queued', 'running')
                LIMIT 1
                """,
                (service_id, kind),
            ).fetchone()
            if active is not None:
                action = "backup" if kind == "backup" else "connection test"
                raise CatalogConflict(f"A {action} is already in progress for this service.")

            attempt_id = str(uuid4())
            ttl = MANUAL_BACKUP_TTL if kind == "backup" else MANUAL_PROBE_TTL
            expires_iso = format_utc(now + ttl)
            conn.execute(
                """
                INSERT INTO attempts (
                    attempt_id, service_id, worker_id, kind, trigger, status,
                    requested_at, expires_at, message
                ) VALUES (?, ?, ?, ?, 'manual', 'queued', ?, ?, ?)
                """,
                (
                    attempt_id,
                    service_id,
                    row["worker_id"],
                    kind,
                    now_iso,
                    expires_iso,
                    f"Waiting for {worker['display_name']} to start.",
                ),
            )
            created = conn.execute(
                "SELECT * FROM attempts WHERE attempt_id = ?", (attempt_id,)
            ).fetchone()
            assert created is not None
            return self._row_to_attempt(created)

    def import_restore_receipt(self, receipt: RestoreReceipt) -> AttemptView:
        """Record restore proof ONLY from a trusted local drill receipt matching every digest."""
        with self._connect(write=True) as conn:
            service = conn.execute(
                "SELECT service_id, source_id FROM services WHERE service_id = ?",
                (str(receipt.service_id),),
            ).fetchone()
            if service is None:
                raise ReceiptMismatchError("Receipt service_id does not exist in catalog")
            if str(service["source_id"]) != str(receipt.source_id):
                raise ReceiptMismatchError("Receipt source_id does not match service")

            attempt = conn.execute(
                """
                SELECT * FROM attempts
                WHERE service_id = ?
                  AND kind = 'backup'
                  AND status = 'verified'
                  AND repository_id = ?
                  AND snapshot_id = ?
                  AND manifest_digest = ?
                """,
                (
                    str(receipt.service_id),
                    receipt.repository_id,
                    receipt.snapshot_id,
                    receipt.manifest_digest,
                ),
            ).fetchone()
            if attempt is None:
                raise ReceiptMismatchError(
                    "Receipt does not match a verified backup snapshot and manifest digest"
                )

            tested_iso = format_utc(receipt.tested_at)
            conn.execute(
                """
                UPDATE attempts
                SET restore_tested_at = ?, restore_drill_id = ?
                WHERE attempt_id = ?
                """,
                (tested_iso, str(receipt.receipt_id), attempt["attempt_id"]),
            )
            updated = conn.execute(
                "SELECT * FROM attempts WHERE attempt_id = ?", (attempt["attempt_id"],)
            ).fetchone()
            assert updated is not None
            return self._row_to_attempt(updated)

    def list_overview(self) -> ServicesOverviewResponse:
        now = self._clock()
        now_iso = format_utc(now)
        assert now_iso is not None

        with self._connect(write=True) as conn:
            self._expire_queued(conn, now_iso)
            worker_rows = conn.execute("SELECT * FROM workers ORDER BY worker_id").fetchall()
            workers: list[WorkerView] = []
            missing_workers: list[WorkerView] = []
            for w in worker_rows:
                w_view = WorkerView(
                    worker_id=str(w["worker_id"]),
                    display_name=str(w["display_name"]),
                    expected=bool(w["expected"]),
                    status=self._worker_status(w, now),
                    last_seen_at=w["last_seen_at"],
                    applied_revision=int(w["applied_revision"]),
                    catalog_mismatch=bool(w["catalog_mismatch"]),
                )
                workers.append(w_view)
                if w_view.expected and w_view.status == "never_reported":
                    missing_workers.append(w_view)

            service_ids = [
                str(r["service_id"])
                for r in conn.execute(
                    "SELECT service_id FROM services WHERE archived_at IS NULL"
                ).fetchall()
            ]
            services = [self._build_service_summary(conn, sid, now) for sid in service_ids]
            services.sort(key=self._service_sort_key)

            bound_pairs = {
                (str(r["worker_id"]), str(r["profile_id"]))
                for r in conn.execute(
                    "SELECT worker_id, profile_id FROM services WHERE archived_at IS NULL"
                ).fetchall()
            }
            all_service_ids = {
                str(r["service_id"])
                for r in conn.execute("SELECT service_id FROM services").fetchall()
            }
            unscheduled: list[UnscheduledProfileView] = []
            for w in worker_rows:
                for raw_p in json.loads(w["reported_profiles_json"] or "[]"):
                    p = ReportedProfile.model_validate(raw_p)
                    if (str(w["worker_id"]), p.profile_id) in bound_pairs or str(
                        p.service_id
                    ) in all_service_ids:
                        continue
                    unscheduled.append(
                        UnscheduledProfileView(
                            worker_id=str(w["worker_id"]),
                            worker_name=str(w["display_name"]),
                            profile_id=p.profile_id,
                            service_id=str(p.service_id),
                            plugin_name=p.plugin_name,
                            display_name=p.display_name,
                            tier=p.tier,
                            scope_summary=p.scope_summary,
                            exclusions_summary=p.exclusions_summary,
                            recovery_note=p.recovery_note,
                        )
                    )

            return ServicesOverviewResponse(
                server_time=now_iso,
                display_timezone=DISPLAY_TIMEZONE,
                services=services,
                unscheduled_profiles=unscheduled,
                missing_workers=missing_workers,
                workers=workers,
            )

    def get_service_detail(self, service_id: str) -> ServiceDetailResponse:
        now = self._clock()
        now_iso = format_utc(now)
        assert now_iso is not None

        with self._connect(write=True) as conn:
            self._expire_queued(conn, now_iso)
            row = conn.execute(
                "SELECT service_id FROM services WHERE service_id = ?", (service_id,)
            ).fetchone()
            if row is None:
                raise CatalogNotFound("Service not found")
            summary = self._build_service_summary(conn, service_id, now)
            attempt_rows = conn.execute(
                """
                SELECT * FROM attempts
                WHERE service_id = ?
                ORDER BY requested_at DESC, rowid DESC
                LIMIT 100
                """,
                (service_id,),
            ).fetchall()
            attempts = [self._row_to_attempt(r) for r in attempt_rows]
            recovery_points = [a for a in attempts if a.kind == "backup" and a.status == "verified"]
            return ServiceDetailResponse(
                server_time=now_iso,
                display_timezone=DISPLAY_TIMEZONE,
                service=summary,
                recovery_points=recovery_points,
                attempts=attempts,
            )

    def list_activity(
        self,
        *,
        service_id: str | None = None,
        worker_id: str | None = None,
        status: str | None = None,
        kind: str | None = None,
        include_archived: bool = True,
        limit: int = 100,
    ) -> ActivityResponse:
        now = self._clock()
        now_iso = format_utc(now)
        assert now_iso is not None
        bounded_limit = max(1, min(limit, 500))

        with self._connect(write=True) as conn:
            self._expire_queued(conn, now_iso)
            clauses: list[str] = []
            params: list[object] = []
            if service_id:
                clauses.append("a.service_id = ?")
                params.append(service_id)
            if worker_id:
                clauses.append("a.worker_id = ?")
                params.append(worker_id)
            if status:
                clauses.append("a.status = ?")
                params.append(status)
            if kind:
                clauses.append("a.kind = ?")
                params.append(kind)
            if not include_archived:
                clauses.append("s.archived_at IS NULL")
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = conn.execute(
                f"""
                SELECT a.*, s.name AS service_name, s.archived_at AS service_archived_at,
                       w.display_name AS worker_name
                FROM attempts a
                JOIN services s ON s.service_id = a.service_id
                JOIN workers w ON w.worker_id = a.worker_id
                {where_sql}
                ORDER BY a.requested_at DESC, a.rowid DESC
                LIMIT ?
                """,
                (*params, bounded_limit),
            ).fetchall()
            items = [
                ActivityItemView(
                    **self._row_to_attempt(r).model_dump(),
                    service_name=str(r["service_name"]),
                    worker_name=str(r["worker_name"]),
                    service_archived=r["service_archived_at"] is not None,
                )
                for r in rows
            ]
            return ActivityResponse(
                server_time=now_iso,
                display_timezone=DISPLAY_TIMEZONE,
                items=items,
            )

    def get_settings_overview(self) -> SettingsOverviewResponse:
        now = self._clock()
        now_iso = format_utc(now)
        assert now_iso is not None
        with self._connect() as conn:
            worker_rows = conn.execute("SELECT * FROM workers ORDER BY worker_id").fetchall()
            workers = [
                WorkerView(
                    worker_id=str(w["worker_id"]),
                    display_name=str(w["display_name"]),
                    expected=bool(w["expected"]),
                    status=self._worker_status(w, now),
                    last_seen_at=w["last_seen_at"],
                    applied_revision=int(w["applied_revision"]),
                    catalog_mismatch=bool(w["catalog_mismatch"]),
                )
                for w in worker_rows
            ]
            archived_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM services WHERE archived_at IS NOT NULL"
                ).fetchone()[0]
            )
        email_configured = bool(
            os.getenv("SMTP_HOST") and os.getenv("SMTP_FROM") and os.getenv("SMTP_TO")
        )
        return SettingsOverviewResponse(
            server_time=now_iso,
            display_timezone=DISPLAY_TIMEZONE,
            retention_note=RETENTION_NOTE,
            retention_policy_url=os.getenv("HB_RETENTION_POLICY_URL") or None,
            monitoring_url=os.getenv("HB_MONITORING_URL") or None,
            email_notifications_configured=email_configured,
            archived_services_count=archived_count,
            workers=workers,
        )

    def _bump_revision(self, conn: sqlite3.Connection) -> int:
        conn.execute("UPDATE catalog_meta SET revision = revision + 1 WHERE id = 1")
        row = conn.execute("SELECT revision FROM catalog_meta WHERE id = 1").fetchone()
        assert row is not None
        return int(row["revision"])

    def _service_sort_key(self, s: ServiceSummaryView) -> tuple[int, int, str]:
        tier_rank = 0 if s.tier == "work" else 1
        attention_codes = {
            "catalog_mismatch",
            "worker_never_reported",
            "worker_offline",
            "profile_missing",
            "failed",
            "overdue",
            "no_verified_backup",
            "unscheduled",
        }
        attention_rank = 0 if s.status_code in attention_codes else 1
        return (tier_rank, attention_rank, s.name.lower())

    def _build_service_summary(
        self, conn: sqlite3.Connection, service_id: str, now: datetime
    ) -> ServiceSummaryView:
        row = conn.execute("SELECT * FROM services WHERE service_id = ?", (service_id,)).fetchone()
        assert row is not None
        worker = conn.execute(
            "SELECT * FROM workers WHERE worker_id = ?", (row["worker_id"],)
        ).fetchone()
        assert worker is not None

        w_status = self._worker_status(worker, now)
        latest_backup_row = conn.execute(
            """
            SELECT * FROM attempts
            WHERE service_id = ? AND kind = 'backup'
            ORDER BY requested_at DESC, rowid DESC
            LIMIT 1
            """,
            (service_id,),
        ).fetchone()
        last_verified_row = conn.execute(
            """
            SELECT * FROM attempts
            WHERE service_id = ? AND kind = 'backup' AND status = 'verified'
            ORDER BY COALESCE(cut_time, finished_at, requested_at) DESC, rowid DESC
            LIMIT 1
            """,
            (service_id,),
        ).fetchone()
        last_restore_row = conn.execute(
            """
            SELECT * FROM attempts
            WHERE service_id = ? AND kind = 'backup' AND status = 'verified'
              AND restore_tested_at IS NOT NULL
            ORDER BY restore_tested_at DESC, rowid DESC
            LIMIT 1
            """,
            (service_id,),
        ).fetchone()

        latest_attempt = self._row_to_attempt(latest_backup_row) if latest_backup_row else None
        last_verified = self._row_to_attempt(last_verified_row) if last_verified_row else None
        last_restore = self._row_to_attempt(last_restore_row) if last_restore_row else None
        latest_is_tested = bool(
            last_verified is not None
            and last_restore is not None
            and last_verified.attempt_id == last_restore.attempt_id
        )

        enabled = bool(row["enabled"])
        schedule_cron: str | None = row["schedule_cron"]
        sync_pending = int(row["desired_revision"]) > int(row["applied_revision"])
        next_runs = next_runs_utc(schedule_cron, enabled=enabled, now=now, count=3)

        status_code, status_label, status_detail, overdue_minutes = self._derive_status(
            row=row,
            worker_name=str(worker["display_name"]),
            worker_status=w_status,
            latest_attempt=latest_attempt,
            last_verified=last_verified,
            latest_is_tested=latest_is_tested,
            now=now,
        )

        return ServiceSummaryView(
            service_id=str(row["service_id"]),
            source_id=str(row["source_id"]),
            name=str(row["name"]),
            tier=row["tier"],
            worker_id=str(row["worker_id"]),
            worker_name=str(worker["display_name"]),
            worker_status=w_status,
            worker_last_seen_at=worker["last_seen_at"],
            profile_id=str(row["profile_id"]),
            plugin_name=str(row["plugin_name"]),
            profile_missing=bool(row["profile_missing"]),
            scope_summary=str(row["scope_summary"]),
            exclusions_summary=str(row["exclusions_summary"]),
            recovery_note=str(row["recovery_note"]),
            schedule_cron=schedule_cron,
            enabled=enabled,
            sync_pending=sync_pending,
            next_runs=next_runs,
            labels=json.loads(row["labels_json"] or "[]"),
            status_code=status_code,
            status_label=status_label,
            status_detail=status_detail,
            overdue_minutes=overdue_minutes,
            latest_attempt=latest_attempt,
            last_verified_attempt=last_verified,
            last_restore_tested_attempt=last_restore,
            latest_verified_is_restore_tested=latest_is_tested,
            retention_note=str(row["retention_note"]),
            retention_policy_url=row["retention_policy_url"]
            or os.getenv("HB_RETENTION_POLICY_URL")
            or None,
            monitoring_url=row["monitoring_url"] or os.getenv("HB_MONITORING_URL") or None,
            archived_at=row["archived_at"],
        )

    def _derive_status(
        self,
        *,
        row: sqlite3.Row,
        worker_name: str,
        worker_status: WorkerStatus,
        latest_attempt: AttemptView | None,
        last_verified: AttemptView | None,
        latest_is_tested: bool,
        now: datetime,
    ) -> tuple[ServiceStatusCode, str, str, int | None]:
        if row["archived_at"] is not None:
            if int(row["desired_revision"]) > int(row["applied_revision"]):
                return (
                    "archived",
                    "Archive pending — backups may continue",
                    f"Waiting for {worker_name} to acknowledge stopping this archived service. Historical evidence remains preserved.",
                    None,
                )
            return (
                "archived",
                "Archived",
                "Automatic backups are stopped. Historical recovery points and restore tests remain preserved.",
                None,
            )
        if worker_status == "never_reported":
            return (
                "worker_never_reported",
                "Worker has never reported",
                f"{worker_name} has not checked in yet. Check that the worker container is running.",
                None,
            )
        if worker_status == "catalog_mismatch":
            return (
                "catalog_mismatch",
                "Catalog mismatch",
                f"{worker_name} is running schedules from a different catalog. Its local backups keep running; reconcile before editing.",
                None,
            )
        if worker_status == "offline":
            return (
                "worker_offline",
                "Worker offline",
                f"No heartbeat from {worker_name}. Current availability is unknown; local schedules continue on the host.",
                None,
            )
        if row["profile_missing"]:
            return (
                "profile_missing",
                "Approved profile missing",
                f"{worker_name} no longer reports profile {row['profile_id']}. Check its local profile configuration.",
                None,
            )
        if latest_attempt and latest_attempt.status in {"queued", "running"}:
            label = "Backup queued" if latest_attempt.status == "queued" else "Backup running"
            detail = (
                latest_attempt.message
                or f"{worker_name} is running a backup and readback verification."
            )
            return ("running", label, detail, None)
        if latest_attempt and latest_attempt.status == "failed":
            return (
                "failed",
                "Last backup failed",
                latest_attempt.message or "Check worker logs and storage access, then retry.",
                None,
            )
        if not row["schedule_cron"]:
            return (
                "unscheduled",
                "Not scheduled",
                "Set a backup schedule to protect this service automatically.",
                None,
            )
        if not row["enabled"]:
            if int(row["desired_revision"]) > int(row["applied_revision"]):
                return (
                    "disabled",
                    "Pause pending — backups may continue",
                    f"Waiting for {worker_name} to acknowledge pausing this schedule.",
                    None,
                )
            return (
                "disabled",
                "Schedule paused",
                "Automatic backups are paused. Re-enable the schedule when ready.",
                None,
            )

        # Check whether a scheduled backup is overdue.
        prev_due = previous_run_utc(row["schedule_cron"], now=now)
        created = parse_utc(row["created_at"])
        if prev_due is not None and (created is None or prev_due > created):
            last_cut = (
                parse_utc(last_verified.cut_time or last_verified.finished_at)
                if last_verified
                else None
            )
            if (last_cut is None or last_cut < prev_due) and (now - prev_due).total_seconds() >= 60:
                mins = max(1, int((now - prev_due).total_seconds() // 60))
                return (
                    "overdue",
                    f"Backup overdue by {mins}m",
                    "A scheduled backup was due without a verified copy yet. Check worker activity or run now.",
                    mins,
                )

        if last_verified is None:
            return (
                "no_verified_backup",
                "No verified backup yet",
                "Run a manual backup now or wait for the next scheduled run.",
                None,
            )

        detail = (
            "Latest verified copy is restore-tested."
            if latest_is_tested
            else "Verified by worker readback. Run an isolated restore drill to confirm recovery."
        )
        return ("healthy", "Protected", detail, None)

    @staticmethod
    def _row_to_attempt(row: sqlite3.Row) -> AttemptView:
        return AttemptView(
            attempt_id=str(row["attempt_id"]),
            service_id=str(row["service_id"]),
            worker_id=str(row["worker_id"]),
            kind=row["kind"],
            trigger=row["trigger"],
            status=row["status"],
            requested_at=str(row["requested_at"]),
            expires_at=row["expires_at"],
            started_at=row["started_at"],
            cut_time=row["cut_time"],
            finished_at=row["finished_at"],
            verified_at=row["verified_at"],
            source_version=row["source_version"],
            repository_id=row["repository_id"],
            snapshot_id=row["snapshot_id"],
            manifest_digest=row["manifest_digest"],
            capture_id=row["capture_id"],
            bytes_total=row["bytes_total"],
            restore_tested_at=row["restore_tested_at"],
            restore_drill_id=row["restore_drill_id"],
            error_code=row["error_code"],
            message=row["message"],
        )
