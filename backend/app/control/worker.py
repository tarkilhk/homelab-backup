"""Autonomous local backup worker with SQLite state, local scheduling, and outbound sync."""

from __future__ import annotations

import fcntl
import logging
import os
import sqlite3
import threading
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Protocol
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
from apscheduler.schedulers.background import BackgroundScheduler  # type: ignore[import-untyped]
from apscheduler.triggers.cron import CronTrigger  # type: ignore[import-untyped]

from app.primary.artifacts import cleanup_abandoned
from app.primary.billing import IMAGES, capture, lab_plan
from app.primary.manifest import Manifest, find_capture
from app.primary.reader import inspect_snapshot, verify_members
from app.primary.restic import Store
from app.primary.worker import BillingSource

from .schemas import (
    DISPLAY_TIMEZONE,
    AttemptReport,
    ReportedProfile,
    WorkerPendingRequest,
    WorkerSyncRequest,
    WorkerSyncResponse,
    format_utc,
    parse_utc,
    utc_now,
)

logger = logging.getLogger(__name__)
_TZ = ZoneInfo(DISPLAY_TIMEZONE)
BUSY_TIMEOUT_MS = 2000

_WORKER_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS worker_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    catalog_id TEXT,
    applied_revision INTEGER NOT NULL DEFAULT 0,
    catalog_mismatch INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS local_schedules (
    service_id TEXT PRIMARY KEY,
    profile_id TEXT NOT NULL,
    schedule_cron TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    revision INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS local_attempts (
    attempt_id TEXT PRIMARY KEY,
    service_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('backup', 'probe')),
    trigger TEXT NOT NULL CHECK (trigger IN ('scheduled', 'manual')),
    status TEXT NOT NULL CHECK (status IN ('running', 'verified', 'failed')),
    started_at TEXT NOT NULL,
    cut_time TEXT,
    finished_at TEXT,
    verified_at TEXT,
    source_version TEXT,
    repository_id TEXT,
    snapshot_id TEXT,
    manifest_digest TEXT,
    capture_id TEXT,
    bytes_total INTEGER,
    error_code TEXT,
    message TEXT,
    acked INTEGER NOT NULL DEFAULT 0,
    reconciled INTEGER NOT NULL DEFAULT 0
);
"""


def _validate_server_url(server_url: str, *, allow_insecure_loopback: bool) -> str:
    cleaned = server_url.rstrip("/")
    parsed = urlsplit(cleaned)
    if parsed.scheme == "https" and parsed.hostname:
        return cleaned
    if (
        allow_insecure_loopback
        and parsed.scheme == "http"
        and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    ):
        return cleaned
    raise ValueError("Worker server_url must use verified HTTPS")


class SnapshotStore(Protocol):
    repository_id: str

    def check_identity(self) -> None: ...
    def snapshots(self) -> list[str]: ...
    def commit(self, root: Path, *, lease_fd: int, tags: tuple[str, ...] = ()) -> str: ...
    def read(self, snapshot_id: str, member: str, limit: int) -> bytes: ...


@dataclass(frozen=True)
class LocalBillingProfile:
    """Approved local source profile bound on this host."""

    profile: ReportedProfile
    source: BillingSource
    app_key: bytes = field(repr=False)


class LocalWorker:
    """One autonomous worker per host. Keeps running even when the central server is down."""

    def __init__(
        self,
        *,
        worker_id: str,
        state_dir: Path,
        scratch_dir: Path,
        scratch_marker: UUID,
        store: SnapshotStore,
        profiles: list[LocalBillingProfile],
        server_url: str,
        token: str,
        http_client: httpx.Client | None = None,
        ca_bundle: Path | None = None,
        allow_insecure_loopback: bool = False,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.worker_id = worker_id
        self.state_dir = state_dir
        self.scratch_dir = scratch_dir
        self.scratch_marker = scratch_marker
        self.store = store
        self.server_url = _validate_server_url(
            server_url, allow_insecure_loopback=allow_insecure_loopback
        )
        self._token = token
        self._http_client = http_client
        self._ca_bundle = ca_bundle
        self._clock = clock
        self._profiles_by_id = {p.profile.profile_id: p for p in profiles}
        self._profiles_by_service = {str(p.profile.service_id): p for p in profiles}
        self._service_locks: dict[str, threading.Lock] = {
            str(p.profile.service_id): threading.Lock() for p in profiles
        }
        self._db_path = self.state_dir / "worker_state.db"
        self._heartbeat_path = self.state_dir / "worker_heartbeat.prom"
        self._scheduler: BackgroundScheduler | None = None
        self._init_state()

    @contextmanager
    def _connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(
            str(self._db_path),
            timeout=BUSY_TIMEOUT_MS / 1000.0,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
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

    def _init_state(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.scratch_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.scratch_dir, 0o700)
        marker_file = self.scratch_dir / ".hb-scratch-id"
        if not marker_file.exists():
            fd = os.open(marker_file, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
            try:
                os.write(fd, str(self.scratch_marker).encode("ascii"))
            finally:
                os.close(fd)
        with self._connect(write=True) as conn:
            conn.executescript(_WORKER_SCHEMA_SQL)
            conn.execute("BEGIN IMMEDIATE")
            meta = conn.execute("SELECT id FROM worker_meta WHERE id = 1").fetchone()
            if meta is None:
                conn.execute(
                    "INSERT INTO worker_meta (id, catalog_id, applied_revision, catalog_mismatch) "
                    "VALUES (1, NULL, 0, 0)"
                )
            # Mark any interrupted running attempts without a publication intent as failed.
            now_iso = format_utc(self._clock())
            conn.execute(
                """
                UPDATE local_attempts
                SET status = 'failed',
                    finished_at = ?,
                    error_code = 'worker_restarted',
                    message = 'Interrupted by worker restart.',
                    acked = 0
                WHERE status = 'running' AND capture_id IS NULL
                """,
                (now_iso,),
            )
        self.write_heartbeat_file()

    def local_schedules(self) -> dict[str, dict[str, object]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM local_schedules ORDER BY service_id").fetchall()
            return {
                str(r["service_id"]): {
                    "service_id": str(r["service_id"]),
                    "profile_id": str(r["profile_id"]),
                    "schedule_cron": r["schedule_cron"],
                    "enabled": bool(r["enabled"]),
                    "revision": int(r["revision"]),
                }
                for r in rows
            }

    def catalog_state(self) -> tuple[str | None, int, bool]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT catalog_id, applied_revision, catalog_mismatch FROM worker_meta WHERE id = 1"
            ).fetchone()
            assert row is not None
            return (
                str(row["catalog_id"]) if row["catalog_id"] is not None else None,
                int(row["applied_revision"]),
                bool(row["catalog_mismatch"]),
            )

    def write_heartbeat_file(self) -> Path:
        """Write local Prometheus textfile metrics atomically (survives server outages)."""
        now_ts = self._clock().timestamp()
        _, _, mismatch = self.catalog_state()
        lines = [
            "# HELP homelab_backup_worker_heartbeat_timestamp_seconds Last local worker heartbeat.",
            "# TYPE homelab_backup_worker_heartbeat_timestamp_seconds gauge",
            f'homelab_backup_worker_heartbeat_timestamp_seconds{{worker="{self.worker_id}"}} {now_ts:.3f}',
            "# HELP homelab_backup_worker_catalog_mismatch Whether worker rejected a mismatched server catalog.",
            "# TYPE homelab_backup_worker_catalog_mismatch gauge",
            f'homelab_backup_worker_catalog_mismatch{{worker="{self.worker_id}"}} {1 if mismatch else 0}',
            "# HELP homelab_backup_service_verified_cut_timestamp_seconds Latest verified source cut time.",
            "# TYPE homelab_backup_service_verified_cut_timestamp_seconds gauge",
        ]
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT service_id, MAX(cut_time) AS last_cut
                FROM local_attempts
                WHERE kind = 'backup' AND status = 'verified' AND cut_time IS NOT NULL
                GROUP BY service_id
                ORDER BY service_id
                """
            ).fetchall()
            for row in rows:
                dt = parse_utc(row["last_cut"])
                if dt is not None:
                    lines.append(
                        f'homelab_backup_service_verified_cut_timestamp_seconds{{worker="{self.worker_id}",service_id="{row["service_id"]}"}} {dt.timestamp():.3f}'
                    )
        payload = ("\n".join(lines) + "\n").encode("utf-8")
        tmp = self.state_dir / f".{self._heartbeat_path.name}.tmp.{os.getpid()}"
        fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o644)
        try:
            os.write(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, self._heartbeat_path)
        return self._heartbeat_path

    def start_scheduler(self, *, sync_interval_seconds: float = 2.0) -> BackgroundScheduler:
        """Start local APScheduler from persisted schedules plus periodic outbound sync."""
        scheduler = BackgroundScheduler(timezone=_TZ)
        self._scheduler = scheduler
        self._reload_scheduler_jobs()
        scheduler.add_job(
            self._sync_tick,
            "interval",
            seconds=sync_interval_seconds,
            id="__worker_sync",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            next_run_time=self._clock(),
        )
        scheduler.start()
        return scheduler

    def stop_scheduler(self) -> None:
        if self._scheduler is not None:
            self._scheduler.shutdown(wait=False)
            self._scheduler = None

    def _reload_scheduler_jobs(self) -> None:
        scheduler = self._scheduler
        if scheduler is None:
            return
        schedules = self.local_schedules()
        active_job_ids: set[str] = set()
        for sid, entry in schedules.items():
            job_id = f"svc:{sid}"
            cron = entry["schedule_cron"]
            enabled = bool(entry["enabled"])
            if enabled and isinstance(cron, str) and cron:
                active_job_ids.add(job_id)
                existing = scheduler.get_job(job_id)
                if existing is None or existing.kwargs.get("expected_cron") != cron:
                    trigger = CronTrigger.from_crontab(cron, timezone=_TZ)
                    scheduler.add_job(
                        self.run_scheduled_backup,
                        trigger,
                        kwargs={"service_id": sid, "expected_cron": cron},
                        id=job_id,
                        replace_existing=True,
                        max_instances=1,
                        coalesce=True,
                    )
        for job in scheduler.get_jobs():
            if job.id.startswith("svc:") and job.id not in active_job_ids:
                scheduler.remove_job(job.id)

    def _sync_tick(self) -> None:
        try:
            self.write_heartbeat_file()
            pending = self._sync_round()
            if pending and self._scheduler is not None:
                # Dispatch requests on the executor so heartbeats survive long captures.
                for req in pending:
                    self._scheduler.add_job(
                        self._run_dispatched_request,
                        args=[req],
                        id=f"req:{req.attempt_id}",
                        replace_existing=False,
                    )
        except Exception:
            logger.debug("Worker sync tick deferred while server unavailable")

    def _run_dispatched_request(self, req: WorkerPendingRequest) -> None:
        self._execute_pending_request(req)
        self.sync_once(execute_requests=False)

    def sync_once(self, *, execute_requests: bool = True) -> WorkerSyncResponse | None:
        """Execute one outbound POST /api/v1/worker/sync exchange.

        Returns None on network/HTTP errors without disturbing local schedules.
        """
        result = self._sync_round_with_response()
        if result is None:
            return None
        sync_resp, pending_to_run = result
        if execute_requests and pending_to_run:
            for req in pending_to_run:
                self._execute_pending_request(req)
            # Push completed/running attempt results right away so UI sees live transitions.
            self.sync_once(execute_requests=False)
        return sync_resp

    def _sync_round(self) -> list[WorkerPendingRequest]:
        result = self._sync_round_with_response()
        return [] if result is None else result[1]

    def _sync_round_with_response(
        self,
    ) -> tuple[WorkerSyncResponse, list[WorkerPendingRequest]] | None:
        catalog_id, applied_revision, _ = self.catalog_state()
        schedules = self.local_schedules()
        unacked_reports = self._collect_unacked_reports()

        payload = WorkerSyncRequest(
            catalog_id=UUID(catalog_id) if catalog_id else None,
            applied_revision=applied_revision,
            applied_service_ids=[UUID(sid) for sid in sorted(schedules)],
            heartbeat_at=self._clock(),
            profiles=[p.profile for p in self._profiles_by_id.values()],
            results=unacked_reports,
        )

        url = f"{self.server_url}/api/v1/worker/sync"
        headers = {"Authorization": f"Bearer {self._token}"}
        try:
            if self._http_client is not None:
                response = self._http_client.post(
                    url, json=payload.model_dump(mode="json"), headers=headers
                )
            else:
                verify: bool | str = str(self._ca_bundle) if self._ca_bundle else True
                with httpx.Client(timeout=15.0, verify=verify) as client:
                    response = client.post(
                        url, json=payload.model_dump(mode="json"), headers=headers
                    )
        except httpx.HTTPError:
            self.write_heartbeat_file()
            return None

        if response.status_code != 200:
            self.write_heartbeat_file()
            return None

        sync_resp = WorkerSyncResponse.model_validate(response.json())
        pending_to_run = self._apply_sync_response(sync_resp)
        self._reload_scheduler_jobs()
        self.write_heartbeat_file()
        return sync_resp, pending_to_run

    def _collect_unacked_reports(self) -> list[AttemptReport]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM local_attempts WHERE acked = 0 ORDER BY started_at ASC LIMIT 200"
            ).fetchall()
        reports: list[AttemptReport] = []
        for r in rows:
            started = parse_utc(r["started_at"])
            assert started is not None
            reports.append(
                AttemptReport(
                    attempt_id=UUID(r["attempt_id"]),
                    service_id=UUID(r["service_id"]),
                    kind=r["kind"],
                    trigger=r["trigger"],
                    status=r["status"],
                    started_at=started,
                    cut_time=parse_utc(r["cut_time"]),
                    finished_at=parse_utc(r["finished_at"]),
                    verified_at=parse_utc(r["verified_at"]),
                    source_version=r["source_version"],
                    repository_id=r["repository_id"],
                    snapshot_id=r["snapshot_id"],
                    manifest_digest=r["manifest_digest"],
                    capture_id=UUID(r["capture_id"]) if r["capture_id"] else None,
                    bytes_total=r["bytes_total"],
                    error_code=r["error_code"],
                    message=r["message"],
                )
            )
        return reports

    def _apply_sync_response(self, resp: WorkerSyncResponse) -> list[WorkerPendingRequest]:
        now = self._clock()
        now_iso = format_utc(now)
        assert now_iso is not None

        with self._connect(write=True) as conn:
            meta = conn.execute(
                "SELECT catalog_id, applied_revision FROM worker_meta WHERE id = 1"
            ).fetchone()
            assert meta is not None
            bound_catalog: str | None = meta["catalog_id"]
            applied_rev = int(meta["applied_revision"])

            # Detect empty, replaced, or rolled-back server catalogs.
            mismatch = (
                resp.catalog_status == "mismatch"
                or (bound_catalog is not None and bound_catalog != resp.catalog_id)
                or resp.revision < applied_rev
            )
            if mismatch:
                conn.execute("UPDATE worker_meta SET catalog_mismatch = 1 WHERE id = 1")
                return []

            # Validate all directives before applying any so a divergent equal-revision
            # rolled-back catalog leaves local_schedules completely untouched.
            all_applied = True
            applicable: list[tuple[str, str, str | None, bool, int]] = []
            for directive in resp.schedules:
                sid = str(directive.service_id)
                local_profile = self._profiles_by_service.get(sid)
                if (
                    local_profile is None
                    or local_profile.profile.profile_id != directive.profile_id
                ):
                    all_applied = False
                    continue
                existing = conn.execute(
                    "SELECT profile_id, schedule_cron, enabled, revision FROM local_schedules WHERE service_id = ?",
                    (sid,),
                ).fetchone()
                if existing is not None:
                    existing_rev = int(existing["revision"])
                    if directive.revision < existing_rev:
                        conn.execute("UPDATE worker_meta SET catalog_mismatch = 1 WHERE id = 1")
                        return []
                    if directive.revision == existing_rev and (
                        str(existing["profile_id"]) != directive.profile_id
                        or existing["schedule_cron"] != directive.schedule_cron
                        or bool(existing["enabled"]) != directive.enabled
                    ):
                        # Equal revision with divergent schedule proves a rolled-back catalog.
                        conn.execute("UPDATE worker_meta SET catalog_mismatch = 1 WHERE id = 1")
                        return []
                applicable.append(
                    (
                        sid,
                        directive.profile_id,
                        directive.schedule_cron,
                        directive.enabled,
                        directive.revision,
                    )
                )

            for sid, profile_id, schedule_cron, enabled, revision in applicable:
                conn.execute(
                    """
                    INSERT INTO local_schedules (
                        service_id, profile_id, schedule_cron, enabled, revision, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(service_id) DO UPDATE SET
                        profile_id = excluded.profile_id,
                        schedule_cron = excluded.schedule_cron,
                        enabled = excluded.enabled,
                        revision = excluded.revision,
                        updated_at = excluded.updated_at
                    """,
                    (
                        sid,
                        profile_id,
                        schedule_cron,
                        1 if enabled else 0,
                        revision,
                        now_iso,
                    ),
                )

            new_applied_rev = max(applied_rev, resp.revision) if all_applied else applied_rev
            conn.execute(
                """
                UPDATE worker_meta
                SET catalog_id = ?, applied_revision = ?, catalog_mismatch = 0
                WHERE id = 1
                """,
                (resp.catalog_id, new_applied_rev),
            )

            for aid in resp.acked_attempt_ids:
                conn.execute(
                    "UPDATE local_attempts SET acked = 1 WHERE attempt_id = ? AND status IN ('verified', 'failed')",
                    (aid,),
                )

            runnable: list[WorkerPendingRequest] = []
            for req in resp.requests:
                exp = parse_utc(req.expires_at)
                if exp is not None and exp <= now:
                    continue
                sid = str(req.service_id)
                local_profile = self._profiles_by_service.get(sid)
                if local_profile is None or local_profile.profile.profile_id != req.profile_id:
                    continue
                already = conn.execute(
                    "SELECT 1 FROM local_attempts WHERE attempt_id = ?",
                    (str(req.attempt_id),),
                ).fetchone()
                if already is None:
                    runnable.append(req)
            return runnable

    def _execute_pending_request(self, req: WorkerPendingRequest) -> None:
        sid = str(req.service_id)
        aid = str(req.attempt_id)
        if req.kind == "probe":
            self.run_probe(sid, attempt_id=aid)
        else:
            self.run_backup(sid, trigger="manual", attempt_id=aid)

    def run_scheduled_backup(
        self, service_id: str, *, expected_cron: str | None = None
    ) -> dict[str, object]:
        """Run a due scheduled backup strictly from local SQLite state (works offline)."""
        entry = self.local_schedules().get(service_id)
        if entry is None or not entry["enabled"]:
            return {"started": False, "status": "skipped"}
        if expected_cron is not None and entry["schedule_cron"] != expected_cron:
            return {"started": False, "status": "skipped"}
        return self.run_backup(service_id, trigger="scheduled")

    def run_probe(self, service_id: str, *, attempt_id: str | None = None) -> dict[str, object]:
        local_profile = self._profiles_by_service.get(service_id)
        if local_profile is None:
            raise ValueError("Unknown local service profile")
        aid = attempt_id or str(uuid4())
        started_iso = format_utc(self._clock())
        assert started_iso is not None
        with self._connect(write=True) as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO local_attempts (
                    attempt_id, service_id, kind, trigger, status, started_at, message, acked
                ) VALUES (?, ?, 'probe', 'manual', 'running', ?, 'Checking source and storage access.', 0)
                """,
                (aid, service_id, started_iso),
            )
            if cur.rowcount == 0:
                return {"attempt_id": aid, "status": "duplicate"}
        try:
            self.store.check_identity()
            if local_profile.source.check() is not True:
                raise RuntimeError("Source health check returned false")
            status = "verified"
            error_code = None
            message = "Connection and storage checks passed."
        except Exception:
            status = "failed"
            error_code = "probe_failed"
            message = "Could not verify source or storage access on this worker."

        finished_iso = format_utc(self._clock())
        with self._connect(write=True) as conn:
            conn.execute(
                """
                UPDATE local_attempts
                SET status = ?,
                    finished_at = ?,
                    verified_at = ?,
                    repository_id = ?,
                    error_code = ?,
                    message = ?,
                    acked = 0
                WHERE attempt_id = ?
                """,
                (
                    status,
                    finished_iso,
                    finished_iso if status == "verified" else None,
                    self.store.repository_id,
                    error_code,
                    message,
                    aid,
                ),
            )
        self.write_heartbeat_file()
        return {"attempt_id": aid, "status": status, "message": message}

    def run_backup(
        self,
        service_id: str,
        *,
        trigger: str = "manual",
        attempt_id: str | None = None,
    ) -> dict[str, object]:
        """Serialised capture -> local restic commit with `service=<uuid>` tag -> verified readback."""
        local_profile = self._profiles_by_service.get(service_id)
        if local_profile is None:
            raise ValueError("Unknown local service profile")
        lock = self._service_locks[service_id]
        if not lock.acquire(blocking=False):
            return {"started": False, "status": "busy"}
        try:
            return self._run_backup_locked(
                local_profile, service_id, trigger=trigger, attempt_id=attempt_id
            )
        finally:
            lock.release()

    def _run_backup_locked(
        self,
        local_profile: LocalBillingProfile,
        service_id: str,
        *,
        trigger: str,
        attempt_id: str | None,
    ) -> dict[str, object]:
        aid = attempt_id or str(uuid4())
        started_iso = format_utc(self._clock())
        assert started_iso is not None

        marker_path = self.scratch_dir / ".hb-scratch-id"
        with marker_path.open("rb") as lease_fh:
            fcntl.flock(lease_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if lease_fh.read(64) != str(self.scratch_marker).encode("ascii"):
                raise ValueError("Unexpected worker scratch marker")

            # Persist the attempt occurrence BEFORE touching source or storage.
            with self._connect(write=True) as conn:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO local_attempts (
                        attempt_id, service_id, kind, trigger, status, started_at, message, acked
                    ) VALUES (?, ?, 'backup', ?, 'running', ?, 'Capturing and verifying backup.', 0)
                    """,
                    (aid, service_id, trigger, started_iso),
                )
                if cur.rowcount == 0:
                    return {"started": False, "attempt_id": aid, "status": "duplicate"}
                pending_row = conn.execute(
                    """
                    SELECT * FROM local_attempts
                    WHERE service_id = ? AND kind = 'backup'
                      AND attempt_id != ?
                      AND capture_id IS NOT NULL
                      AND snapshot_id IS NULL
                      AND reconciled = 0
                    ORDER BY started_at DESC
                    LIMIT 1
                    """,
                    (service_id, aid),
                ).fetchone()

            plan = lab_plan(local_profile.app_key)
            stable_tag = f"service={service_id}"
            generation_id: str | None = None

            try:
                self.store.check_identity()
                recovered: tuple[str, Manifest] | None = None
                if pending_row is not None and pending_row["status"] != "verified":
                    recovered = self._reconcile_pending(pending_row, local_profile.app_key)
                    with self._connect(write=True) as conn:
                        if recovered is not None:
                            conn.execute(
                                "UPDATE local_attempts SET reconciled = 1, snapshot_id = ? WHERE attempt_id = ?",
                                (recovered[0], pending_row["attempt_id"]),
                            )
                        else:
                            conn.execute(
                                "UPDATE local_attempts SET reconciled = 1 WHERE attempt_id = ?",
                                (pending_row["attempt_id"],),
                            )

                if recovered is not None:
                    snapshot_id, manifest = recovered
                    message = "Reconciled and verified prior backup snapshot."
                else:
                    capture_uuid = uuid4()
                    with capture(
                        plan,
                        self.scratch_dir,
                        self.scratch_marker,
                        capture_uuid,
                        local_profile.app_key,
                        IMAGES,
                        "local",
                        local_profile.source.drain,
                        local_profile.source.dump,
                        local_profile.source.files,
                        local_profile.source.check,
                    ) as (stage_root, manifest):
                        generation_id = str(manifest.capture_id)
                        with self._connect(write=True) as conn:
                            conn.execute(
                                """
                                UPDATE local_attempts
                                SET capture_id = ?, manifest_digest = ?, repository_id = ?, acked = 0
                                WHERE attempt_id = ?
                                """,
                                (
                                    generation_id,
                                    manifest.digest,
                                    self.store.repository_id,
                                    aid,
                                ),
                            )
                        self.store.check_identity()
                        snapshot_id = self.store.commit(
                            stage_root,
                            lease_fd=lease_fh.fileno(),
                            tags=(stable_tag,),
                        )
                        read = lambda name, limit: self.store.read(snapshot_id, name, limit)
                        if inspect_snapshot(plan, read) != manifest:
                            raise ValueError("Readback manifest mismatch")
                        verify_members(manifest, read)
                    message = "Verified by worker readback."

                self.store.check_identity()
                finished_iso = format_utc(self._clock())
                bytes_total = sum(m.size_bytes for m in manifest.members)
                source_version = f"billing-v1:{IMAGES[0][:12]}"
                with self._connect(write=True) as conn:
                    conn.execute(
                        """
                        UPDATE local_attempts
                        SET status = 'verified',
                            cut_time = ?,
                            finished_at = ?,
                            verified_at = ?,
                            source_version = ?,
                            repository_id = ?,
                            snapshot_id = ?,
                            manifest_digest = ?,
                            capture_id = ?,
                            bytes_total = ?,
                            error_code = NULL,
                            message = ?,
                            acked = 0
                        WHERE attempt_id = ?
                        """,
                        (
                            format_utc(manifest.cut_time),
                            finished_iso,
                            finished_iso,
                            source_version,
                            self.store.repository_id,
                            snapshot_id,
                            manifest.digest,
                            str(manifest.capture_id),
                            bytes_total,
                            message,
                            aid,
                        ),
                    )
                self.write_heartbeat_file()
                return {
                    "started": True,
                    "attempt_id": aid,
                    "status": "verified",
                    "snapshot_id": snapshot_id,
                    "manifest_digest": manifest.digest,
                    "repository_id": self.store.repository_id,
                }
            except Exception:
                finished_iso = format_utc(self._clock())
                err_code = "publication_uncertain" if generation_id else "capture_failed"
                msg = (
                    "Backup upload requires reconciliation before retrying."
                    if generation_id
                    else "Backup capture or verification failed on this worker."
                )
                with self._connect(write=True) as conn:
                    conn.execute(
                        """
                        UPDATE local_attempts
                        SET status = 'failed',
                            finished_at = ?,
                            error_code = ?,
                            message = ?,
                            acked = 0
                        WHERE attempt_id = ?
                        """,
                        (finished_iso, err_code, msg, aid),
                    )
                self.write_heartbeat_file()
                return {
                    "started": True,
                    "attempt_id": aid,
                    "status": "failed",
                    "error": msg,
                }

    def _reconcile_pending(
        self, pending_row: sqlite3.Row, app_key: bytes
    ) -> tuple[str, Manifest] | None:
        if pending_row["repository_id"] != self.store.repository_id:
            raise ValueError("Repository changed")
        cap_id = pending_row["capture_id"]
        digest = pending_row["manifest_digest"]
        if cap_id and (self.scratch_dir / str(UUID(cap_id))).exists():
            cleanup_abandoned(
                self.scratch_dir, scratch_id=self.scratch_marker, capture_id=UUID(cap_id)
            )
        if not cap_id or not digest:
            return None
        # Narrowly typed cast for Store-compatible reconciliation.
        found = find_capture(self.store, cap_id, digest)  # type: ignore[arg-type]
        if not found:
            return None
        sid, raw = found
        manifest = Manifest.decode(raw, lab_plan(app_key))
        verify_members(manifest, lambda name, limit: self.store.read(sid, name, limit))
        return sid, manifest


def create_local_restic_store(repo_path: Path, password_file: Path, binary: Path) -> Store:
    """Open an existing restic repository or initialize a fresh disposable one."""
    if (repo_path / "config").exists():
        # Read repository ID from config via a quick init-free check.
        # For disposable fixtures, prefer explicit Store.initialize or Store(..., repo_id).
        raise ValueError("Pass explicit repository_id when opening an existing repository")
    return Store.initialize(repo_path, password_file, binary)
