"""Autonomous local backup worker with SQLite state, local scheduling, and outbound sync."""

from __future__ import annotations

import fcntl
import logging
import os
import queue
import shutil
import sqlite3
import ssl
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager, nullcontext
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

from app.primary.artifacts import (
    cleanup_abandoned,
    staging,
    validate_backup_artifact,
    write_backup_bytes,
    write_backup_file,
)
from app.primary.barrier import writer_barrier
from app.primary.billing import IMAGES, capture, lab_plan
from app.primary.exporter import EXPORT_MAX_BYTES, HEADER_LIMIT, MEMBER, Export
from app.primary.exporter import Source as ExportSource
from app.primary.manifest import MAX_BYTES, Manifest, find_capture
from app.primary.reader import inspect_snapshot, read_export, verify_export_stream, verify_members
from app.primary.restic import StorageRefusedError, Store

from .recovery_manual import (
    RECOVERY_MANUAL_LIMIT,
    RECOVERY_MANUAL_MEMBER,
    RecoverySpec,
    render_recovery_manual,
    verify_recovery_manual,
)


class BillingSource(Protocol):
    def drain(self) -> AbstractContextManager[None]: ...
    def check(self) -> bool: ...
    def dump(self) -> bytes: ...
    def files(self) -> tuple[Path, Path]: ...


from .schemas import (
    DISPLAY_TIMEZONE,
    AttemptReport,
    ReportedProfile,
    WorkerPendingRequest,
    WorkerSyncRequest,
    WorkerSyncResponse,
    format_utc,
    next_runs_utc,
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
    """Approved local Invoice Ninja composite source bound on this host."""

    profile: ReportedProfile
    source: BillingSource
    app_key: bytes = field(repr=False)


@dataclass(frozen=True)
class LocalExportProfile:
    """Approved local work-service export source bound on this host."""

    profile: ReportedProfile
    source: ExportSource
    export_bytes: Callable[[], bytes] | None = None
    check: Callable[[], bool] = lambda: True
    barrier_dir: Path | None = None
    barrier_pause_seconds: float = 5.0
    barrier_ready_seconds: float = 2.0
    export_to_file: Callable[[Path], None] | None = None
    recovery_spec: RecoverySpec | None = None


LocalProfile = LocalBillingProfile | LocalExportProfile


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
        profiles: list[LocalProfile],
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
        for p in profiles:
            if isinstance(p, LocalBillingProfile):
                if (
                    p.profile.plugin_name != "invoiceninja_composite"
                    or p.profile.source_id != UUID(int=12)
                ):
                    raise ValueError("Billing profile and source binding mismatch")
            else:
                if (
                    p.profile.source_id != p.source.source_id
                    or p.profile.plugin_name != p.source.service
                ):
                    raise ValueError("Export profile and source binding mismatch")
        self._service_locks: dict[str, threading.Lock] = {
            str(p.profile.service_id): threading.Lock() for p in profiles
        }
        # Serialize host-local scratch leases across distinct services on the same worker.
        self._scratch_lock = threading.Lock()
        self._db_path = self.state_dir / "worker_state.db"
        self._heartbeat_path = self.state_dir / "worker_heartbeat.prom"
        self._scheduler: BackgroundScheduler | None = None
        self._stop_event = threading.Event()
        self._sync_thread: threading.Thread | None = None
        self._request_thread: threading.Thread | None = None
        self._request_queue: queue.Queue[WorkerPendingRequest | None] = queue.Queue()
        self._enqueued_ids: set[str] = set()
        self._enqueued_lock = threading.Lock()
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
        # Reclaim any crashed streaming temp files/directories left under scratch_dir.
        for entry in self.scratch_dir.iterdir():
            if entry.name.startswith(
                (".stream-", ".mysql-", ".pg-", ".sqlite-", ".zipdb-", ".termix-")
            ):
                try:
                    if entry.is_dir():
                        shutil.rmtree(entry, ignore_errors=True)
                    else:
                        entry.unlink(missing_ok=True)
                except OSError:
                    pass
        with self._connect(write=True) as conn:
            conn.executescript(_WORKER_SCHEMA_SQL)
            conn.execute("BEGIN IMMEDIATE")
            meta = conn.execute("SELECT id FROM worker_meta WHERE id = 1").fetchone()
            if meta is None:
                conn.execute(
                    "INSERT INTO worker_meta (id, catalog_id, applied_revision, catalog_mismatch) "
                    "VALUES (1, NULL, 0, 0)"
                )
            # Mark any interrupted running attempts without a publication digest as failed,
            # while cleaning abandoned staging directories on restart.
            now_iso = format_utc(self._clock())
            abandoned_rows = conn.execute(
                "SELECT capture_id FROM local_attempts WHERE status = 'running' AND capture_id IS NOT NULL AND manifest_digest IS NULL"
            ).fetchall()
            for ab in abandoned_rows:
                cid = ab["capture_id"]
                if cid and (self.scratch_dir / str(UUID(cid))).exists():
                    cleanup_abandoned(
                        self.scratch_dir, scratch_id=self.scratch_marker, capture_id=UUID(cid)
                    )
            conn.execute(
                """
                UPDATE local_attempts
                SET status = 'failed',
                    finished_at = ?,
                    error_code = 'worker_restarted',
                    message = 'Interrupted by worker restart.',
                    acked = 0
                WHERE status = 'running' AND manifest_digest IS NULL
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
            "# HELP homelab_backup_service_expected_interval_seconds Expected max seconds between verified cuts including verification grace.",
            "# TYPE homelab_backup_service_expected_interval_seconds gauge",
        ]
        now_dt = self._clock()
        with self._connect() as conn:
            verified_rows = conn.execute(
                """
                SELECT service_id, MAX(cut_time) AS last_cut
                FROM local_attempts
                WHERE kind = 'backup' AND status = 'verified' AND cut_time IS NOT NULL
                GROUP BY service_id
                ORDER BY service_id
                """
            ).fetchall()
            verified_by_sid = {
                str(r["service_id"]): parse_utc(r["last_cut"]) for r in verified_rows
            }
            sched_rows = conn.execute(
                "SELECT service_id, schedule_cron, enabled FROM local_schedules ORDER BY service_id"
            ).fetchall()
            emitted_sids: set[str] = set()
            for srow in sched_rows:
                sid = str(srow["service_id"])
                if not srow["enabled"] or not srow["schedule_cron"]:
                    continue
                emitted_sids.add(sid)
                cut_dt = verified_by_sid.get(sid)
                cut_val = cut_dt.timestamp() if cut_dt is not None else 0.0
                lines.append(
                    f'homelab_backup_service_verified_cut_timestamp_seconds{{worker="{self.worker_id}",service_id="{sid}"}} {cut_val:.3f}'
                )
                upcoming = next_runs_utc(
                    str(srow["schedule_cron"]), enabled=True, now=now_dt, count=2
                )
                if len(upcoming) == 2:
                    t1, t2 = parse_utc(upcoming[0]), parse_utc(upcoming[1])
                    interval = (
                        max(600.0, (t2 - t1).total_seconds() + 600.0) if t1 and t2 else 3600.0
                    )
                else:
                    interval = 86400.0 + 600.0
                lines.append(
                    f'homelab_backup_service_expected_interval_seconds{{worker="{self.worker_id}",service_id="{sid}"}} {interval:.3f}'
                )
            for sid, cut_dt in sorted(verified_by_sid.items()):
                if sid not in emitted_sids and cut_dt is not None:
                    lines.append(
                        f'homelab_backup_service_verified_cut_timestamp_seconds{{worker="{self.worker_id}",service_id="{sid}"}} {cut_dt.timestamp():.3f}'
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
        """Start local APScheduler for cron jobs plus dedicated sync and request threads.

        Keeping heartbeat/sync on its own daemon thread ensures long-running backups
        never starve heartbeats or flip the worker to offline.
        """
        self._stop_event.clear()
        scheduler = BackgroundScheduler(timezone=_TZ)
        self._scheduler = scheduler
        self._reload_scheduler_jobs()
        scheduler.start()

        self._request_thread = threading.Thread(
            target=self._request_loop,
            name=f"hb-worker-req-{self.worker_id}",
            daemon=True,
        )
        self._request_thread.start()

        self._sync_thread = threading.Thread(
            target=self._sync_loop,
            args=(sync_interval_seconds,),
            name=f"hb-worker-sync-{self.worker_id}",
            daemon=True,
        )
        self._sync_thread.start()
        return scheduler

    def stop_scheduler(self) -> None:
        self._stop_event.set()
        self._request_queue.put(None)
        if self._scheduler is not None:
            self._scheduler.shutdown(wait=False)
            self._scheduler = None
        if self._sync_thread is not None:
            self._sync_thread.join(timeout=3.0)
            self._sync_thread = None
        if self._request_thread is not None:
            self._request_thread.join(timeout=3.0)
            self._request_thread = None
        with self._enqueued_lock:
            self._enqueued_ids.clear()

    def _sync_loop(self, sync_interval_seconds: float) -> None:
        while not self._stop_event.is_set():
            self._sync_tick()
            self._stop_event.wait(sync_interval_seconds)

    def _request_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                req = self._request_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if req is None:
                break
            aid = str(req.attempt_id)
            try:
                self._run_dispatched_request(req)
            except Exception:
                logger.exception("Unhandled error in dispatched worker request %s", aid)
            finally:
                with self._enqueued_lock:
                    self._enqueued_ids.discard(aid)

    def _enqueue_request(self, req: WorkerPendingRequest) -> None:
        aid = str(req.attempt_id)
        with self._enqueued_lock:
            if aid in self._enqueued_ids:
                return
            self._enqueued_ids.add(aid)
        self._request_queue.put(req)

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
            if pending:
                for req in pending:
                    self._enqueue_request(req)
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
                verify: bool | ssl.SSLContext = (
                    ssl.create_default_context(cafile=str(self._ca_bundle))
                    if self._ca_bundle
                    else True
                )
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
        return self.run_backup(
            service_id,
            trigger="scheduled",
            expected_cron=expected_cron,
            require_enabled_schedule=True,
        )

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
            ok = (
                local_profile.source.check()
                if isinstance(local_profile, LocalBillingProfile)
                else local_profile.check()
            )
            if ok is not True:
                raise RuntimeError("Source health check returned false")
            status = "verified"
            error_code = None
            message = "Connection and storage checks passed."
        except StorageRefusedError:
            status = "failed"
            error_code = "storage_refused"
            message = "Storage refused the request on this worker."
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
        expected_cron: str | None = None,
        require_enabled_schedule: bool = False,
    ) -> dict[str, object]:
        """Serialised capture -> local restic commit with `service=<uuid>` tag -> verified readback."""
        local_profile = self._profiles_by_service.get(service_id)
        if local_profile is None:
            raise ValueError("Unknown local service profile")
        lock = self._service_locks[service_id]
        if not lock.acquire(blocking=False):
            return {"started": False, "status": "busy"}
        try:
            with self._scratch_lock:
                if require_enabled_schedule:
                    # Recheck persisted schedule AFTER acquiring scratch lock so an archive/disable
                    # acknowledged while waiting never executes a stale capture.
                    entry = self.local_schedules().get(service_id)
                    if entry is None or not entry["enabled"]:
                        return {"started": False, "status": "skipped"}
                    if expected_cron is not None and entry["schedule_cron"] != expected_cron:
                        return {"started": False, "status": "skipped"}
                return self._run_backup_locked(
                    local_profile, service_id, trigger=trigger, attempt_id=attempt_id
                )
        finally:
            lock.release()

    def _run_backup_locked(
        self,
        local_profile: LocalProfile,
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

            stable_tag = f"service={service_id}"
            generation_id: str | None = None

            def _record_for_aid(gid: str, dig: str | None, ver: str | None = None) -> None:
                self._record_intent(aid, gid, dig, ver)

            try:
                self.store.check_identity()
                if isinstance(local_profile, LocalBillingProfile):
                    (
                        snapshot_id,
                        manifest_digest,
                        capture_uuid_str,
                        cut_dt,
                        bytes_total,
                        source_version,
                        message,
                    ) = self._execute_billing_backup(
                        local_profile,
                        aid=aid,
                        pending_row=pending_row,
                        stable_tag=stable_tag,
                        lease_fd=lease_fh.fileno(),
                        record_generation=_record_for_aid,
                    )
                    generation_id = capture_uuid_str
                else:
                    (
                        snapshot_id,
                        manifest_digest,
                        capture_uuid_str,
                        cut_dt,
                        bytes_total,
                        source_version,
                        message,
                    ) = self._execute_export_backup(
                        local_profile,
                        aid=aid,
                        pending_row=pending_row,
                        stable_tag=stable_tag,
                        lease_fd=lease_fh.fileno(),
                        record_generation=_record_for_aid,
                    )
                    generation_id = capture_uuid_str

                self.store.check_identity()
                finished_iso = format_utc(self._clock())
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
                            format_utc(cut_dt),
                            finished_iso,
                            finished_iso,
                            source_version,
                            self.store.repository_id,
                            snapshot_id,
                            manifest_digest,
                            capture_uuid_str,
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
                    "manifest_digest": manifest_digest,
                    "repository_id": self.store.repository_id,
                }
            except StorageRefusedError:
                finished_iso = format_utc(self._clock())
                msg = "Storage refused the last upload. Check storage access, then retry."
                with self._connect(write=True) as conn:
                    conn.execute(
                        """
                        UPDATE local_attempts
                        SET status = 'failed',
                            finished_at = ?,
                            error_code = 'storage_refused',
                            message = ?,
                            acked = 0
                        WHERE attempt_id = ?
                        """,
                        (finished_iso, msg, aid),
                    )
                self.write_heartbeat_file()
                return {
                    "started": True,
                    "attempt_id": aid,
                    "status": "failed",
                    "error_code": "storage_refused",
                    "error": msg,
                }
            except Exception as exc:
                logger.warning(
                    "Worker backup failed for service %s (attempt %s): %s: %s",
                    service_id,
                    aid,
                    type(exc).__name__,
                    str(exc)[:300],
                )
                finished_iso = format_utc(self._clock())
                with self._connect() as conn:
                    # Only classify as publication_uncertain once manifest_digest was persisted
                    # immediately before store.commit(); pre-upload capture errors are capture_failed.
                    row_now = conn.execute(
                        "SELECT manifest_digest FROM local_attempts WHERE attempt_id = ?", (aid,)
                    ).fetchone()
                    commit_started = bool(row_now and row_now["manifest_digest"])
                err_code = (
                    "publication_uncertain"
                    if (generation_id or commit_started)
                    else "capture_failed"
                )
                msg = (
                    "Backup upload requires reconciliation before retrying."
                    if err_code == "publication_uncertain"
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
                    "error_code": err_code,
                    "error": msg,
                }

    def _record_intent(
        self,
        attempt_id: str,
        generation_id: str,
        digest: str | None,
        source_version: str | None = None,
    ) -> None:
        with self._connect(write=True) as conn:
            conn.execute(
                """
                UPDATE local_attempts
                SET capture_id = ?,
                    manifest_digest = COALESCE(?, manifest_digest),
                    repository_id = ?,
                    source_version = COALESCE(?, source_version),
                    acked = 0
                WHERE attempt_id = ?
                """,
                (generation_id, digest, self.store.repository_id, source_version, attempt_id),
            )

    def _finalize_pending(self, pending_id: str, snapshot_id: str | None) -> None:
        now_iso = format_utc(self._clock())
        with self._connect(write=True) as conn:
            # Always terminate an interrupted running attempt so the server never stays stuck running.
            conn.execute(
                """
                UPDATE local_attempts
                SET reconciled = 1,
                    snapshot_id = COALESCE(?, snapshot_id),
                    status = CASE WHEN status = 'running' THEN 'failed' ELSE status END,
                    finished_at = COALESCE(finished_at, ?),
                    error_code = CASE WHEN status = 'running' THEN 'publication_uncertain' ELSE error_code END,
                    acked = 0
                WHERE attempt_id = ?
                """,
                (snapshot_id, now_iso, pending_id),
            )

    def _execute_billing_backup(
        self,
        local_profile: LocalBillingProfile,
        *,
        aid: str,
        pending_row: sqlite3.Row | None,
        stable_tag: str,
        lease_fd: int,
        record_generation: Callable[[str, str | None, str | None], None],
    ) -> tuple[str, str, str, datetime, int, str, str]:
        plan = lab_plan(local_profile.app_key)
        recovered: tuple[str, Manifest] | None = None
        if pending_row is not None and pending_row["status"] != "verified":
            recovered = self._reconcile_pending(pending_row, local_profile.app_key)
            self._finalize_pending(
                str(pending_row["attempt_id"]), recovered[0] if recovered else None
            )

        if recovered is not None:
            snapshot_id, manifest = recovered
            message = "Reconciled and verified prior backup snapshot."
        else:
            capture_uuid = uuid4()
            # Record capture_id BEFORE staging so any interrupted staging directory is reclaimed on restart.
            record_generation(str(capture_uuid), None, None)
            billing_spec = RecoverySpec(
                capture_kind="billing",
                service_id=str(local_profile.profile.service_id),
                profile_id=local_profile.profile.profile_id,
                display_name=local_profile.profile.display_name,
                worker_id=self.worker_id,
                version=f"billing-v1:{IMAGES[0][:12]}",
                scope_summary=local_profile.profile.scope_summary,
                exclusions_summary=local_profile.profile.exclusions_summary,
                recovery_note=local_profile.profile.recovery_note,
            )
            rendered_manual: list[bytes] = []

            def _build_billing_manual(cut_ts: datetime) -> bytes:
                raw_manual = render_recovery_manual(
                    billing_spec, cut_time=cut_ts, archive_member="data/database.sql"
                )
                rendered_manual.append(raw_manual)
                return raw_manual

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
                recovery_manual=_build_billing_manual,
            ) as (stage_root, manifest):
                record_generation(str(manifest.capture_id), manifest.digest, None)
                self.store.check_identity()
                snapshot_id = self.store.commit(
                    stage_root,
                    lease_fd=lease_fd,
                    tags=(stable_tag, local_profile.profile.profile_id),
                )
                read = lambda name, limit: self.store.read(snapshot_id, name, limit)
                if inspect_snapshot(plan, read) != manifest:
                    raise ValueError("Readback manifest mismatch")
                verify_members(manifest, read)
                assert rendered_manual, "Billing recovery manual was not generated"
                manual_readback = read(RECOVERY_MANUAL_MEMBER, RECOVERY_MANUAL_LIMIT)
                verify_recovery_manual(
                    manual_readback,
                    expected=rendered_manual[0],
                    spec=billing_spec,
                    forbidden_secrets=(self._token,),
                )
            message = "Verified by worker readback."

        bytes_total = sum(m.size_bytes for m in manifest.members)
        source_version = f"billing-v1:{IMAGES[0][:12]}"
        return (
            snapshot_id,
            manifest.digest,
            str(manifest.capture_id),
            manifest.cut_time,
            bytes_total,
            source_version,
            message,
        )

    def _execute_export_backup(
        self,
        local_profile: LocalExportProfile,
        *,
        aid: str,
        pending_row: sqlite3.Row | None,
        stable_tag: str,
        lease_fd: int,
        record_generation: Callable[[str, str | None, str | None], None],
    ) -> tuple[str, str, str, datetime, int, str, str]:
        recovered: tuple[str, Export] | None = None
        if pending_row is not None and pending_row["status"] != "verified":
            recovered = self._reconcile_pending_export(pending_row, local_profile.source)
            self._finalize_pending(
                str(pending_row["attempt_id"]), recovered[0] if recovered else None
            )

        if recovered is not None:
            snapshot_id, export_manifest = recovered
            message = "Reconciled and verified prior backup snapshot."
        else:
            if local_profile.check() is not True:
                raise RuntimeError("Source health check failed")
            capture_uuid = uuid4()
            if (local_profile.barrier_dir is None) != (
                local_profile.source.method == "online_dump"
            ):
                raise ValueError("Source writer barrier configuration mismatch")
            barrier_ctx = (
                writer_barrier(
                    local_profile.barrier_dir,
                    pause_seconds=local_profile.barrier_pause_seconds,
                    ready_seconds=local_profile.barrier_ready_seconds,
                )
                if local_profile.barrier_dir is not None
                else nullcontext()
            )
            spec = local_profile.recovery_spec or RecoverySpec(
                capture_kind="export_path",
                service_id=str(local_profile.profile.service_id),
                profile_id=local_profile.profile.profile_id,
                display_name=local_profile.profile.display_name,
                worker_id=self.worker_id,
                version=local_profile.source.version,
                scope_summary=local_profile.profile.scope_summary,
                exclusions_summary=local_profile.profile.exclusions_summary,
                recovery_note=local_profile.profile.recovery_note,
            )
            # Record capture_id + original source version BEFORE staging so crash cleanup & upgrade reconciliation work.
            record_generation(str(capture_uuid), None, local_profile.source.version)

            stream_tmp: Path | None = None
            try:
                if local_profile.export_to_file is not None:
                    stream_tmp = self.scratch_dir / f".stream-{capture_uuid}.tmp"
                    with barrier_ctx:
                        cut = datetime.now(timezone.utc)
                        local_profile.export_to_file(stream_tmp)
                    manual_bytes = render_recovery_manual(spec, cut_time=cut, archive_member=MEMBER)
                    with staging(
                        self.scratch_dir,
                        scratch_id=self.scratch_marker,
                        capture_id=capture_uuid,
                        source_id=local_profile.source.source_id,
                        quota_bytes=EXPORT_MAX_BYTES + 2 * HEADER_LIMIT + RECOVERY_MANUAL_LIMIT,
                        deadline=time.monotonic() + 2400,
                    ) as stage:
                        result = write_backup_file(
                            stage,
                            MEMBER,
                            stream_tmp,
                            cut_time=cut,
                            consistency_method=local_profile.source.method,
                        )
                        header = Export.header_from_stats(
                            local_profile.source,
                            capture_uuid,
                            cut,
                            size_bytes=result.sidecar.size_bytes,
                            sha256=result.sidecar.sha256,
                        )
                        export_manifest = Export.decode(header, local_profile.source)
                        if result.sidecar != export_manifest.sidecar():
                            raise ValueError("Export sidecar mismatch")
                        validate_backup_artifact(stage.root, result.sidecar)
                        stage.write_manifest(header)
                        stage.write_recovery_manual(manual_bytes)
                        stage.check()
                        record_generation(
                            str(capture_uuid),
                            export_manifest.digest,
                            local_profile.source.version,
                        )
                        self.store.check_identity()
                        snapshot_id = self.store.commit(
                            stage.root,
                            lease_fd=lease_fd,
                            tags=(stable_tag, local_profile.profile.profile_id),
                        )
                        stage.check()
                else:
                    if local_profile.export_bytes is None:
                        raise ValueError("Profile has neither export_to_file nor export_bytes")
                    with barrier_ctx:
                        cut = datetime.now(timezone.utc)
                        data = local_profile.export_bytes()
                    header = Export.header(local_profile.source, capture_uuid, cut, data)
                    export_manifest = Export.decode(header, local_profile.source)
                    export_manifest.verify(data)
                    manual_bytes = render_recovery_manual(
                        spec, cut_time=export_manifest.cut_time, archive_member=MEMBER
                    )
                    with staging(
                        self.scratch_dir,
                        scratch_id=self.scratch_marker,
                        capture_id=capture_uuid,
                        source_id=local_profile.source.source_id,
                        quota_bytes=EXPORT_MAX_BYTES + 2 * HEADER_LIMIT + RECOVERY_MANUAL_LIMIT,
                        deadline=time.monotonic() + 300,
                    ) as stage:
                        result = write_backup_bytes(
                            stage,
                            MEMBER,
                            data,
                            cut_time=export_manifest.cut_time,
                            consistency_method=export_manifest.consistency,
                        )
                        if result.sidecar != export_manifest.sidecar():
                            raise ValueError("Export sidecar mismatch")
                        validate_backup_artifact(stage.root, result.sidecar)
                        stage.write_manifest(header)
                        stage.write_recovery_manual(manual_bytes)
                        stage.check()
                        record_generation(
                            str(capture_uuid),
                            export_manifest.digest,
                            local_profile.source.version,
                        )
                        self.store.check_identity()
                        snapshot_id = self.store.commit(
                            stage.root,
                            lease_fd=lease_fd,
                            tags=(stable_tag, local_profile.profile.profile_id),
                        )
                        stage.check()
            finally:
                if stream_tmp is not None and stream_tmp.exists():
                    try:
                        stream_tmp.unlink()
                    except OSError:
                        pass
            # Verify full encrypted readback + RECOVERY.txt manual before reporting success.
            verify_export_stream(
                self.store,  # type: ignore[arg-type]
                local_profile.source,
                snapshot_id,
                export_manifest.digest,
            )
            manual_readback = self.store.read(
                snapshot_id, RECOVERY_MANUAL_MEMBER, RECOVERY_MANUAL_LIMIT
            )
            verify_recovery_manual(
                manual_readback,
                expected=manual_bytes,
                spec=spec,
                forbidden_secrets=(self._token,),
            )
            message = "Verified by worker readback."

        source_version = f"{local_profile.source.service}:{local_profile.source.version}"
        return (
            snapshot_id,
            export_manifest.digest,
            str(export_manifest.capture_id),
            export_manifest.cut_time,
            export_manifest.size_bytes,
            source_version,
            message,
        )

    def _reconcile_pending_export(
        self, pending_row: sqlite3.Row, source: ExportSource
    ) -> tuple[str, Export] | None:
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
        found = find_capture(self.store, cap_id, digest)  # type: ignore[arg-type]
        if not found:
            return None
        sid, raw = found
        # Reconcile against the original source version recorded before upload so upgrades do not stall recovery.
        recorded_ver = pending_row["source_version"]
        if isinstance(recorded_ver, str) and ":" in recorded_ver:
            recorded_ver = recorded_ver.split(":", 1)[1]
        reconcile_source = (
            ExportSource(
                source_id=source.source_id,
                service=source.service,
                version=recorded_ver,
            )
            if isinstance(recorded_ver, str) and recorded_ver
            else source
        )
        export_manifest = Export.decode(raw, reconcile_source)
        read_export(self.store, reconcile_source, sid, export_manifest.digest)  # type: ignore[arg-type]
        return sid, export_manifest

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
