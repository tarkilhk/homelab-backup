"""APScheduler configuration and job management.

Responsibilities:
- Provide a singleton `AsyncIOScheduler` instance
- Load enabled `Job`s from DB on startup and schedule them
- Execute a scheduled job by creating a `Run` row and invoking the configured plugin
- On errors (including missing plugin), mark the run as failed instead of creating dummy artifacts
- Provide helpers to trigger the same logic immediately (manual run)
"""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Literal, Optional
from urllib.parse import urlsplit

from apscheduler.schedulers.asyncio import AsyncIOScheduler  # type: ignore[import-untyped]
from apscheduler.triggers.cron import CronTrigger  # type: ignore[import-untyped]
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.capture import CaptureError, Failure, run_capture
from app.core.db import SessionLocal
from app.core.notifier import send_failure_email
from app.core.plugins.base import BackupContext
from app.core.profiles import ProfileError, bound_source
from app.core.target_locks import get_target_operation_lock
from app.domain.enums import (
    MaintenanceJobType,
    RunOperation,
    RunStatus,
    TargetRunOperation,
    TargetRunStatus,
)
from app.models import Job as JobModel
from app.models import MaintenanceJob as MaintenanceJobModel
from app.models import MaintenanceRun as MaintenanceRunModel
from app.models import Run as RunModel
from app.models import Target as TargetModel
from app.models import TargetRun as TargetRunModel
from app.services.jobs import (
    ACTIVE_RUN_STATES,
    PilotConflict,
    job_dispatch,
    pilot_binding,
    run_job_for_tag,
)
from app.services.retention import apply_retention, apply_retention_all

logger = logging.getLogger(__name__)

_PROFILE_REJECTED = Failure.PROFILE.value
_CAPTURE_FAILED = Failure.FAILED.value


def _canonical_source_origin(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Source base_url must be a string")
    parsed = urlsplit(value)
    hostname = parsed.hostname
    if hostname is None:
        raise ValueError("Source base_url has no hostname")
    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme.lower() == "https" else 80
    normalized_host = hostname.lower()
    if ":" in normalized_host:
        normalized_host = f"[{normalized_host}]"
    return f"{parsed.scheme.lower()}://{normalized_host}:{port}"


# Global scheduler instance
_scheduler: Optional[AsyncIOScheduler] = None


# Unified scheduling abstraction (no DB inheritance)
@dataclass
class ScheduledItem:
    """DTO for items that can be scheduled by APScheduler."""

    kind: Literal["backup", "maintenance"]
    id: int
    name: str
    schedule_cron: str
    enabled: bool

    @staticmethod
    def from_backup_job(job: JobModel) -> "ScheduledItem":
        """Adapt a backup Job to ScheduledItem."""
        return ScheduledItem(
            kind="backup",
            id=job.id,
            name=job.name,
            schedule_cron=job.schedule_cron,
            enabled=job.enabled,
        )

    @staticmethod
    def from_maintenance_job(job: MaintenanceJobModel) -> "ScheduledItem":
        """Adapt a MaintenanceJob to ScheduledItem."""
        return ScheduledItem(
            kind="maintenance",
            id=job.id,
            name=job.name,
            schedule_cron=job.schedule_cron,
            enabled=job.enabled,
        )


def _scheduler_item_id(kind: Literal["backup", "maintenance"], item_id: int) -> str:
    """Return the stable APScheduler identity for a persisted item."""

    return f"{kind}:{item_id}"


def get_scheduler() -> AsyncIOScheduler:
    """Get the global scheduler instance."""
    global _scheduler
    if _scheduler is None:
        _scheduler = AsyncIOScheduler(
            timezone="Asia/Singapore",
            job_defaults={
                "coalesce": True,
                "max_instances": 1,
            },
        )
        # Log creation once to aid diagnostics in early startup
        _log_event(
            "scheduler_created",
            timezone="Asia/Singapore",
            coalesce=True,
            max_instances=1,
        )
    return _scheduler


def _log_event(event_name: str, **fields: object) -> None:
    """Emit a log line with text message and structured context via `extra`.

    The message is a concise 'event | k=v ...' line to keep parity with other
    modules, and the `extra` dict carries structured fields for future handlers.
    """
    # Build a readable message while still using lazy params
    if fields:
        keys = sorted(fields.keys())
        tmpl = " ".join(f"{k}=%s" for k in keys)
        values = tuple(fields[k] for k in keys)
        msg = "%s | " + tmpl
        args = (event_name, *values)

        # Avoid reserved LogRecord attribute collisions in `extra`
        reserved_keys = {
            "name",
            "msg",
            "message",
            "asctime",
            "levelname",
            "levelno",
            "pathname",
            "filename",
            "module",
            "exc_info",
            "exc_text",
            "stack_info",
            "lineno",
            "funcName",
            "created",
            "msecs",
            "relativeCreated",
            "thread",
            "threadName",
            "processName",
            "process",
            "args",
        }
        safe_extra: dict[str, object] = {"event": event_name}
        for k, v in fields.items():
            safe_key = k if k not in reserved_keys else f"field_{k}"
            safe_extra[safe_key] = v

        logger.info(msg, *args, extra=safe_extra)
    else:
        logger.info("%s", event_name, extra={"event": event_name})


def _create_run(db: Session, job: JobModel, triggered_by: str) -> RunModel:
    """Create and persist a Run row in running state for this job execution."""
    started_at = datetime.now(timezone.utc)
    run = RunModel(
        job_id=job.id,
        started_at=started_at,
        status=RunStatus.RUNNING.value,
        operation=RunOperation.BACKUP.value,
        message=f"Run started (triggered_by={triggered_by})",
        logs_text=f"Run started at {started_at.isoformat()} (triggered_by={triggered_by})",
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    _log_event(
        "run_started",
        job_id=job.id,
        run_id=run.id,
        triggered_by=triggered_by,
        started_at=run.started_at,
    )
    return run


def _session_factory_for(db: Session) -> sessionmaker:
    """Build a session factory bound to the same engine as ``db``."""

    bind = db.get_bind()
    if bind is None:
        if SessionLocal is None:
            raise RuntimeError("Database session factory is not initialized")
        return SessionLocal
    engine = bind.engine if isinstance(bind, Connection) else bind
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


def _perform_target_run(db: Session, job: JobModel, run: RunModel, *, target_id: int) -> dict:
    """Execute a plugin for a specific target and record a TargetRun; return summary dict."""
    from app.models import TargetRun as TargetRunModel

    started_at = datetime.now(timezone.utc)
    target_run = TargetRunModel(
        run_id=run.id,
        target_id=target_id,
        started_at=started_at,
        status=TargetRunStatus.RUNNING.value,
        operation=TargetRunOperation.BACKUP.value,
        message="Target run started",
        logs_text=f"Target run started at {started_at.isoformat()}",
    )
    db.add(target_run)
    db.commit()
    db.refresh(target_run)

    operation_lock = get_target_operation_lock(target_id)
    if not operation_lock.acquire(blocking=False):
        finished_at = datetime.now(timezone.utc)
        message = "Skipped: another backup or restore is already using this target"
        target_run.finished_at = finished_at
        target_run.status = TargetRunStatus.SKIPPED.value
        target_run.message = message
        target_run.logs_text = (
            target_run.logs_text or ""
        ) + f"\nSkipped at {finished_at.isoformat()}: target busy"
        db.add(target_run)
        db.commit()
        db.refresh(target_run)
        return {
            "target_id": target_id,
            "status": TargetRunStatus.SKIPPED.value,
            "error": "target_busy",
        }

    try:
        target = db.get(TargetModel, target_id)
        if target is None or target.archived_at is not None or job.archived_at is not None:
            raise ProfileError("Target missing")
        profile = bound_source(target.plugin_name, target.plugin_config_json)
        plugin_key = profile.plugin_name
        config_dict = profile.config
        target_slug = target.slug

        # Snapshot only restore provenance before handing mutable config to the plugin.
        source_identity: dict[str, object] = {}
        if plugin_key in {"postgresql", "calcom", "hindsight"}:
            source_identity = {
                key: config_dict[key]
                for key in ("host", "port", "database", "user")
                if key in config_dict
            }
        if plugin_key == "invoiceninja":
            source_identity["base_url"] = _canonical_source_origin(config_dict["base_url"])

        source_identity["profile_id"] = profile.profile_id
        ctx = BackupContext(
            job_id=str(job.id),
            target_id=str(target_id),
            config=config_dict,
            metadata={"target_slug": target_slug, "profile_id": profile.profile_id},
        )
        _log_event(
            "plugin_start",
            job_id=job.id,
            run_id=run.id,
            target_run_id=target_run.id,
            plugin=plugin_key,
        )

        validated_artifact = run_capture(plugin_key, ctx)
        artifact_path = validated_artifact.path

        finished_at = datetime.now(timezone.utc)
        target_run.finished_at = finished_at
        target_run.status = TargetRunStatus.SUCCESS.value
        target_run.message = "Run completed successfully"
        target_run.generation_id = uuid.uuid4().hex
        target_run.artifact_path = artifact_path
        target_run.artifact_bytes = validated_artifact.size_bytes
        target_run.sha256 = validated_artifact.sha256
        target_run.source_identity_json = json.dumps(
            source_identity, sort_keys=True, separators=(",", ":")
        )
        target_run.logs_text = (
            target_run.logs_text or ""
        ) + f"\nCompleted at {finished_at.isoformat()}"
        db.add(target_run)
        db.commit()
        db.refresh(target_run)

        _log_event(
            "plugin_success",
            job_id=job.id,
            run_id=run.id,
            target_run_id=target_run.id,
            plugin=plugin_key,
        )

        # Apply retention cleanup for this job/target after successful backup
        try:
            retention_result = apply_retention(db, job.id, target_id, lock_held=True)
            if retention_result["failed_count"]:
                from app.services.maintenance import MaintenanceService

                maintenance = MaintenanceService(db).get_job_by_key("retention_cleanup_nightly")
                if maintenance is not None:
                    db.add(
                        MaintenanceRunModel(
                            maintenance_job_id=maintenance.id,
                            started_at=finished_at,
                            finished_at=datetime.now(timezone.utc),
                            status=RunStatus.FAILED.value,
                            message="Post-capture expiry failed",
                            result_json=json.dumps(
                                {
                                    "failed_count": retention_result["failed_count"],
                                    "deleted_count": retention_result["delete_count"],
                                }
                            ),
                        )
                    )
                    db.commit()
                _log_event("retention_post_backup_error", job_id=job.id, target_id=target_id)
            if reason := retention_result.get("suspension_reason"):
                _log_event(
                    "retention_post_backup_suspended",
                    job_id=job.id,
                    target_id=target_id,
                    reason=reason,
                )
            elif retention_result.get("delete_count", 0) > 0:
                _log_event(
                    "retention_post_backup",
                    job_id=job.id,
                    target_id=target_id,
                    deleted=retention_result["delete_count"],
                    kept=retention_result["keep_count"],
                )
        except Exception:
            db.rollback()
            # Cleanup has its own outcome. The capture has already committed.
            _log_event(
                "retention_post_backup_error",
                job_id=job.id,
                target_id=target_id,
            )

        return {
            "target_id": target_id,
            "status": TargetRunStatus.SUCCESS.value,
            "error": None,
            "artifact_path": artifact_path,
        }
    except Exception as exc:
        # Only fixed diagnostics may cross the capture boundary.
        rejected = isinstance(exc, ProfileError)
        reason = _PROFILE_REJECTED if rejected else _CAPTURE_FAILED
        if isinstance(exc, CaptureError):
            reason = exc.failure.value
            rejected = exc.failure == Failure.PROFILE
        finished_at = datetime.now(timezone.utc)
        target_run.finished_at = finished_at
        target_run.status = TargetRunStatus.FAILED.value
        target_run.message = reason
        target_run.logs_text = (
            target_run.logs_text or ""
        ) + f"\nFailed at {finished_at.isoformat()}: {reason}"
        db.add(target_run)
        db.commit()
        db.refresh(target_run)
        if not rejected:
            try:
                send_failure_email(
                    f"[Backup Failure] Job {job.id}",
                    f"Job ID: {job.id}\nRun ID: {run.id}\nTarget ID: {target_id}\n"
                    f"TargetRun ID: {target_run.id}\nStarted: {target_run.started_at}\n"
                    f"Finished: {finished_at}\nError: {reason}\n",
                )
            except Exception:
                pass
        _log_event(
            "source_rejected" if rejected else "plugin_error",
            job_id=job.id,
            run_id=run.id,
            target_run_id=target_run.id,
            target_id=target_id,
        )
        return {"target_id": target_id, "status": TargetRunStatus.FAILED.value, "error": reason}
    finally:
        operation_lock.release()


def _queue_pilot_request(db: Session, job: JobModel) -> RunModel | None:
    owner = job_dispatch(db, job)
    if owner == "web":
        return None
    if owner == "blocked":
        raise PilotConflict

    # Serialize double-clicks and the worker's scheduled claim in SQLite.
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    run = (
        db.query(RunModel)
        .filter(RunModel.job_id == job.id, RunModel.status.in_(ACTIVE_RUN_STATES))
        .first()
    )
    if run is None:
        run = RunModel(job_id=job.id, status=RunStatus.QUEUED.value)
        db.add(run)
    db.commit()
    return run


def run_job_immediately(db: Session, job_id: int, triggered_by: str = "manual") -> RunModel:
    """Execute the job immediately and return the created Run row.

    This is used by the API "Run now" endpoint so both manual and scheduled
    runs share the exact same logic.
    """
    _log_event("manual_run_trigger", job_id=job_id, triggered_by=triggered_by)
    job = db.get(JobModel, job_id)
    if job is None or job.archived_at is not None:
        _log_event("manual_job_missing", job_id=job_id)
        raise ValueError("Job not found")
    if queued := _queue_pilot_request(db, job):
        return queued
    # Create parent run and perform per-target runs
    run = _create_run(db, job, triggered_by)
    from app.services.jobs import resolve_tag_to_targets

    targets = resolve_tag_to_targets(db, job.tag_id)
    results: list[dict] = []
    for t in targets:
        results.append(_perform_target_run(db, job, run, target_id=int(t.id)))
    _finalize_run_from_results(db, run, results)
    _emit_run_finished_event(job_id=job.id, run=run, triggered_by=triggered_by)
    _log_event("manual_run_complete", job_id=job.id, run_id=run.id, status=run.status)
    return run


def _finalize_run_from_results(db: Session, run: RunModel, results: list[dict]) -> None:
    """Finalize a run based on per-target results and persist updates."""
    try:
        run.finished_at = datetime.now(timezone.utc)
        total = len(results)
        success_count = sum(1 for r in results if r.get("status") == TargetRunStatus.SUCCESS.value)
        fail_count = sum(1 for r in results if r.get("status") == TargetRunStatus.FAILED.value)
        skipped_count = sum(1 for r in results if r.get("status") == TargetRunStatus.SKIPPED.value)
        if total == 0:
            run.status = RunStatus.FAILED.value
            run.message = "Failed: no targets resolved for this job"
            db.add(run)
            db.commit()
            db.refresh(run)
            return
        any_fail = fail_count > 0
        any_success = success_count > 0
        if skipped_count == total:
            run.status = RunStatus.SKIPPED.value
        elif any_fail or skipped_count:
            run.status = RunStatus.PARTIAL.value if any_success else RunStatus.FAILED.value
        else:
            run.status = RunStatus.SUCCESS.value
        if run.status == RunStatus.SUCCESS.value:
            run.message = f"Completed successfully for {success_count}/{total} targets"
        elif run.status == RunStatus.PARTIAL.value:
            run.message = (
                f"Partial: {success_count} succeeded, {fail_count} failed, "
                f"{skipped_count} skipped (of {total})"
            )
        elif run.status == RunStatus.SKIPPED.value:
            run.message = f"Skipped: all {skipped_count} targets were already in use"
        else:
            run.message = f"Failed: {fail_count}/{total} targets failed"
        db.add(run)
        db.commit()
        db.refresh(run)
    except Exception:
        pass


def _emit_run_finished_event(*, job_id: int, run: RunModel, triggered_by: str) -> None:
    """Emit a run_finished event with duration metadata."""
    try:
        duration_sec = None
        if run.started_at and run.finished_at:
            duration_sec = (run.finished_at - run.started_at).total_seconds()
        _log_event(
            "run_finished",
            job_id=job_id,
            run_id=run.id,
            triggered_by=triggered_by,
            finished_at=run.finished_at,
            status=run.status,
            duration_sec=duration_sec,
            message=run.message,
        )
    except Exception:
        pass


def _fail_run(db: Session, run: RunModel, *, message: str) -> None:
    """Mark a run failed with a terminal timestamp."""
    finished_at = datetime.now(timezone.utc)
    run.finished_at = finished_at
    run.status = RunStatus.FAILED.value
    run.message = message
    run.logs_text = (run.logs_text or "") + f"\nFailed at {finished_at.isoformat()}: {message}"
    db.add(run)
    db.commit()
    db.refresh(run)


def _skip_run(db: Session, run: RunModel, *, message: str) -> None:
    """Mark a dispatch as skipped without presenting it as a backup attempt."""
    finished_at = datetime.now(timezone.utc)
    run.finished_at = finished_at
    run.status = RunStatus.SKIPPED.value
    run.message = message
    run.logs_text = (run.logs_text or "") + f"\nSkipped at {finished_at.isoformat()}: {message}"
    db.add(run)
    db.commit()
    db.refresh(run)


def _run_manual_job_in_background(
    session_factory: Callable[[], Session],
    job_id: int,
    run_id: int,
    triggered_by: str,
) -> None:
    db = session_factory()
    run: RunModel | None = None
    job: JobModel | None = None
    try:
        job = db.get(JobModel, job_id)
        run = db.get(RunModel, run_id)
        if job is not None and job.archived_at is not None and run is not None:
            _fail_run(db, run, message="Job was archived before dispatch")
            return
        if job is None or run is None:
            _log_event("manual_run_missing", job_id=job_id, run_id=run_id)
            return
        from app.services.jobs import resolve_tag_to_targets

        targets = resolve_tag_to_targets(db, job.tag_id)
        results: list[dict] = []
        for t in targets:
            results.append(_perform_target_run(db, job, run, target_id=int(t.id)))
        _finalize_run_from_results(db, run, results)
        _emit_run_finished_event(job_id=job.id, run=run, triggered_by=triggered_by)
        _log_event("manual_run_complete", job_id=job.id, run_id=run.id, status=run.status)
    except Exception:
        logger.error(
            "Manual run failed in background | job_id=%s run_id=%s",
            job_id,
            run_id,
        )
        if run is not None and job is not None:
            try:
                _fail_run(db, run, message="Run failed in background execution")
                _emit_run_finished_event(job_id=job.id, run=run, triggered_by=triggered_by)
                _log_event(
                    "manual_run_complete",
                    job_id=job.id,
                    run_id=run.id,
                    status=run.status,
                )
            except Exception:
                pass
    finally:
        db.close()


def trigger_job_async(db: Session, job_id: int, triggered_by: str = "manual") -> RunModel:
    """Create a Run and dispatch job execution in a background thread."""
    _log_event("manual_run_trigger", job_id=job_id, triggered_by=triggered_by)
    job = db.get(JobModel, job_id)
    if job is None or job.archived_at is not None:
        _log_event("manual_job_missing", job_id=job_id)
        raise ValueError("Job not found")
    if queued := _queue_pilot_request(db, job):
        return queued
    run = _create_run(db, job, triggered_by)
    try:
        session_factory = _session_factory_for(db)
        th = threading.Thread(
            target=_run_manual_job_in_background,
            args=(session_factory, job.id, run.id, triggered_by),
            daemon=True,
        )
        th.start()
        _log_event(
            "manual_run_dispatched",
            job_id=job.id,
            run_id=run.id,
            triggered_by=triggered_by,
        )
    except Exception:
        _log_event("manual_run_dispatch_failed", job_id=job.id, run_id=run.id)
        _fail_run(db, run, message="Run dispatch failed")
        raise RuntimeError("Run dispatch failed") from None
    return run


def _execute_job_for_target(db: Session, job: JobModel, run: RunModel, target_id: int) -> dict:
    """Execute a single job for a specific target and record a TargetRun."""
    return _perform_target_run(db, job, run, target_id=target_id)


def scheduled_tick_with_session(
    db: Session,
    job_id: int,
    *,
    billing_runner: Callable[[Session, RunModel, int], dict] | None = None,
    queued_run: RunModel | None = None,
) -> dict:
    """Execute scheduler tick for a job using an existing DB session.

    Returns the summary dict from run_job_for_tag: {started: bool, results: [...]}.
    """
    _log_event("scheduled_tick_start", job_id=job_id)
    job = db.get(JobModel, job_id)
    if job is None or job.archived_at is not None or (not job.enabled and queued_run is None):
        _log_event("job_missing", job_id=job_id)
        return {"started": False, "results": []}
    if billing_runner is None and job_dispatch(db, job) != "web":
        return {"started": False, "results": []}
    if not job.tag_id:
        _log_event("job_missing_tag", job_id=job_id)
        return {"started": False, "results": []}

    persisted_job_id = int(job.id)
    session_factory = _session_factory_for(db)
    run_holder: dict[str, RunModel | int] = {}
    first_failures: dict[int, str] = {}

    def start_run() -> None:
        if queued_run is None:
            run = _create_run(db, job, triggered_by="scheduler")
        else:
            run = queued_run
            run.status = RunStatus.RUNNING.value
            run.started_at = datetime.now(timezone.utc)
            db.commit()
        run_holder["run"] = run
        run_holder["run_id"] = int(run.id)

    def run_target(target_id: int) -> dict:
        run_id = run_holder.get("run_id")
        if not isinstance(run_id, int):
            raise RuntimeError("Scheduled run was not initialized")
        worker_db = session_factory()
        try:
            worker_job = worker_db.get(JobModel, persisted_job_id)
            worker_run = worker_db.get(RunModel, run_id)
            if worker_job is None or worker_run is None:
                raise RuntimeError("Scheduled run context no longer exists")
            if billing_runner is not None:
                return billing_runner(worker_db, worker_run, target_id)
            result = _perform_target_run(
                worker_db,
                worker_job,
                worker_run,
                target_id=target_id,
            )
            if result["status"] == TargetRunStatus.FAILED.value:
                first_failures.setdefault(target_id, result["error"])
            return result
        finally:
            worker_db.close()

    summary = run_job_for_tag(
        db,
        job_id=job.id,
        tag_id=job.tag_id,
        runner=run_target,
        max_concurrency=5,
        max_retries=0 if billing_runner is not None else 1,
        no_overlap=True,
        on_started=start_run,
    )
    if not summary.get("started"):
        if summary.get("reason") == "overlap":
            skipped_run = _create_run(db, job, triggered_by="scheduler")
            _skip_run(
                db,
                skipped_run,
                message="Skipped: previous run is still in progress",
            )
            _emit_run_finished_event(
                job_id=job.id,
                run=skipped_run,
                triggered_by="scheduler",
            )
        _log_event(
            "scheduled_tick_skipped",
            job_id=job_id,
            tag_id=job.tag_id,
            reason=summary.get("reason"),
        )
        return summary

    run_value = run_holder.get("run")
    if not isinstance(run_value, RunModel):
        raise RuntimeError("Scheduled run was not initialized")
    run = run_value
    results = summary.get("results", [])
    # The generic worker can also return an unexpected exception as text.
    for result in results:
        if (
            result["status"] != TargetRunStatus.SUCCESS.value
            and result["target_id"] in first_failures
        ):
            result["status"] = TargetRunStatus.FAILED.value
            result["error"] = first_failures[result["target_id"]]
        if result.get("error") not in (None, "target_busy", *Failure):
            result["error"] = _CAPTURE_FAILED
    _finalize_run_from_results(db, run, results)
    # Emit a run_finished event for scheduled runs as well
    try:
        duration_sec = None
        if run.started_at and run.finished_at:
            duration_sec = (run.finished_at - run.started_at).total_seconds()
        _log_event(
            "run_finished",
            job_id=job.id,
            run_id=run.id,
            triggered_by="manual" if queued_run else "scheduler",
            finished_at=run.finished_at,
            status=run.status,
            duration_sec=duration_sec,
            message=run.message,
        )
    except Exception:
        pass
    # Emit per-target outcomes for observability
    try:
        for r in results:
            _log_event(
                "scheduled_target_result",
                job_id=job.id,
                tag_id=job.tag_id,
                target_id=r.get("target_id"),
                status=r.get("status"),
                error=r.get("error"),
            )
    except Exception:
        pass
    _log_event(
        "scheduled_tick_done",
        job_id=job_id,
        tag_id=job.tag_id,
        started=summary.get("started"),
        resolved_count=len(results),
        deduped_count=len({r.get("target_id") for r in results}),
    )
    return summary


def scheduled_tick(job_id: int) -> None:
    """Entry point for APScheduler to execute tag-based jobs on tick."""
    from app.core.db import get_session

    db = next(get_session())
    try:
        scheduled_tick_with_session(db, job_id)
    finally:
        db.close()


def _scheduled_job(job_id: int) -> None:
    """Execute a scheduled tag-based backup job."""
    _log_event("scheduled_job_trigger", job_id=job_id)
    from app.core.db import get_session

    db = next(get_session())
    try:
        job = db.get(JobModel, job_id)
        if job is None or job.archived_at is not None:
            _log_event("job_missing", job_id=job_id)
            return
        scheduled_tick_with_session(db, job_id)
        _log_event("scheduled_job_complete", job_id=job_id)
    finally:
        db.close()


def execute_maintenance_job(maintenance_job_id: int) -> None:
    """Execute a maintenance job by ID.

    Creates a MaintenanceRun, executes the task based on job_type, and updates the run.
    """
    import json

    from app.core.db import get_session
    from app.services.maintenance import MaintenanceService

    db = next(get_session())
    try:
        svc = MaintenanceService(db)
        job = svc.get_job(maintenance_job_id)
        if job is None or not job.enabled:
            _log_event("maintenance_job_missing", maintenance_job_id=maintenance_job_id)
            return

        # Create MaintenanceRun in running state
        started_at = datetime.now(timezone.utc)
        run = MaintenanceRunModel(
            maintenance_job_id=job.id,
            started_at=started_at,
            status=RunStatus.RUNNING.value,
            message=f"Maintenance job started: {job.name}",
        )
        db.add(run)
        db.commit()
        db.refresh(run)

        _log_event(
            "maintenance_run_started",
            maintenance_job_id=job.id,
            maintenance_run_id=run.id,
            job_type=job.job_type,
            job_name=job.name,
        )

        # Execute based on job_type
        try:
            if job.job_type == MaintenanceJobType.RETENTION_CLEANUP.value:
                result = apply_retention_all(db)
                run.finished_at = datetime.now(timezone.utc)
                reason = result.get("suspension_reason")
                run.status = (
                    RunStatus.FAILED.value
                    if result.get("failed_count")
                    else (RunStatus.SKIPPED.value if reason else RunStatus.SUCCESS.value)
                )
                run.message = reason or (
                    f"Retention cleanup completed: {result.get('targets_processed', 0)} targets processed"
                )
                run.result_json = json.dumps(
                    {
                        "targets_processed": result.get("targets_processed", 0),
                        "deleted_count": result.get("delete_count", 0),
                        "kept_count": result.get("keep_count", 0),
                        "failed_count": result.get("failed_count", 0),
                        "suspension_reason": reason,
                    }
                )
                _log_event(
                    (
                        "maintenance_run_failed"
                        if result.get("failed_count")
                        else ("maintenance_run_skipped" if reason else "maintenance_run_success")
                    ),
                    maintenance_job_id=job.id,
                    maintenance_run_id=run.id,
                    targets_processed=result.get("targets_processed", 0),
                    deleted_count=result.get("delete_count", 0),
                )
            else:
                raise ValueError(f"Unknown maintenance job_type: {job.job_type}")
        except Exception:
            run.finished_at = datetime.now(timezone.utc)
            run.status = RunStatus.FAILED.value
            run.message = "Maintenance job failed"
            run.result_json = json.dumps({"error": run.message})
            _log_event(
                "maintenance_run_failed",
                maintenance_job_id=job.id,
                maintenance_run_id=run.id,
            )

        db.add(run)
        db.commit()
    except Exception:
        _log_event("maintenance_job_execution_error", maintenance_job_id=maintenance_job_id)
    finally:
        db.close()


def scheduled_dispatch(kind: str, job_id: int) -> None:
    """Unified dispatcher for scheduled jobs (backup or maintenance).

    Routes execution to the appropriate executor based on kind.
    """
    if kind == "backup":
        scheduled_tick(job_id)
    elif kind == "maintenance":
        execute_maintenance_job(job_id)
    else:
        _log_event("scheduled_dispatch_unknown_kind", kind=kind, job_id=job_id)


def nightly_retention_cleanup() -> None:
    """Dispatch the configured nightly job only when enabled."""
    from app.core.db import get_session
    from app.services.maintenance import MaintenanceService

    db = next(get_session())
    try:
        svc = MaintenanceService(db)
        job = svc.get_job_by_key("retention_cleanup_nightly")
        if job and job.enabled:
            execute_maintenance_job(job.id)
    except Exception:
        _log_event("nightly_retention_error")
    finally:
        db.close()


def reconcile_interrupted_runs(
    db: Session,
    *,
    finished_at: datetime | None = None,
) -> dict[str, int]:
    """Make attempts abandoned by an earlier process terminal and truthful.

    Only the web scheduler's own attempts can be considered abandoned here.
    An isolated billing worker can outlive a console restart.
    """

    observed_at = finished_at or datetime.now(timezone.utc)
    interrupted_message = "Interrupted by application restart"
    targets_query = db.query(TargetRunModel).filter_by(status=RunStatus.RUNNING.value)
    runs_query = db.query(RunModel).filter_by(status=RunStatus.RUNNING.value)
    if binding := pilot_binding(db):
        # Only the worker holding the scratch lock can reconcile pilot runs.
        targets_query = targets_query.filter(~TargetRunModel.run.has(job_id=binding[0]))
        runs_query = runs_query.filter(RunModel.job_id.is_distinct_from(binding[0]))
    target_runs = targets_query.all()
    runs = runs_query.all()
    maintenance_runs = (
        db.query(MaintenanceRunModel)
        .filter(MaintenanceRunModel.status == RunStatus.RUNNING.value)
        .all()
    )

    for target_run in target_runs:
        target_run.status = RunStatus.FAILED.value
        target_run.finished_at = observed_at
        target_run.message = interrupted_message
    for run in runs:
        run.status = RunStatus.FAILED.value
        run.finished_at = observed_at
        run.message = interrupted_message
    for maintenance_run in maintenance_runs:
        maintenance_run.status = RunStatus.FAILED.value
        maintenance_run.finished_at = observed_at
        maintenance_run.message = interrupted_message

    reconciled = {
        "runs": len(runs),
        "target_runs": len(target_runs),
        "maintenance_runs": len(maintenance_runs),
    }

    db.commit()
    _log_event("interrupted_runs_reconciled", **reconciled)
    return reconciled


def schedule_jobs_on_startup(scheduler: AsyncIOScheduler, db: Session) -> None:
    """Load enabled jobs from DB (backup and maintenance) and schedule them with APScheduler.

    - Uses unified scheduling abstraction (ScheduledItem + dispatcher)
    - Uses cron in `jobs.schedule_cron` or `maintenance_jobs.schedule_cron`
    - Ensures `max_instances=1` via scheduler job_defaults or per-job arg
    """
    reconcile_interrupted_runs(db)

    # In tests, a dummy scheduler may be provided without `add_job`.
    if not hasattr(scheduler, "add_job"):
        return

    # Load enabled backup jobs
    enabled_backup_jobs = (
        db.query(JobModel).filter(JobModel.enabled.is_(True), JobModel.archived_at.is_(None)).all()
    )

    # Load enabled maintenance jobs
    enabled_maintenance_jobs = (
        db.query(MaintenanceJobModel).filter(MaintenanceJobModel.enabled.is_(True)).all()
    )

    _log_event(
        "scheduler_load_jobs_start",
        backup_jobs=len(enabled_backup_jobs),
        maintenance_jobs=len(enabled_maintenance_jobs),
    )

    # Adapt both types to ScheduledItem
    scheduled_items: list[ScheduledItem] = []
    for job in enabled_backup_jobs:
        if job_dispatch(db, job) == "web":
            scheduled_items.append(ScheduledItem.from_backup_job(job))
    for maintenance_job in enabled_maintenance_jobs:
        scheduled_items.append(ScheduledItem.from_maintenance_job(maintenance_job))

    scheduled_count: int = 0
    invalid_count: int = 0

    # Schedule all items using unified logic
    for item in scheduled_items:
        try:
            trigger = CronTrigger.from_crontab(item.schedule_cron)
        except Exception:
            _log_event(
                "invalid_cron", kind=item.kind, job_id=item.id, schedule_cron=item.schedule_cron
            )
            invalid_count += 1
            continue

        # Use namespaced IDs to avoid collisions
        scheduler_id = _scheduler_item_id(item.kind, item.id)
        scheduler.add_job(
            func=scheduled_dispatch,
            trigger=trigger,
            id=scheduler_id,
            name=item.name,
            replace_existing=True,
            kwargs={"kind": item.kind, "job_id": item.id},
            max_instances=1,
        )
        scheduled_count += 1
        _log_event(
            "job_scheduled",
            kind=item.kind,
            job_id=item.id,
            scheduler_id=scheduler_id,
            name=item.name,
            schedule_cron=item.schedule_cron,
        )

    _log_event(
        "scheduler_load_jobs_done",
        backup_jobs=len(enabled_backup_jobs),
        maintenance_jobs=len(enabled_maintenance_jobs),
        scheduled=scheduled_count,
        invalid_cron=invalid_count,
    )


def reschedule_job(job_id: int, schedule_cron: str, enabled: bool = True) -> bool:
    """Reschedule a specific job with new cron expression.

    Returns True if successful, False if job not found or invalid cron.
    """
    scheduler = get_scheduler()
    if not hasattr(scheduler, "remove_job") or not hasattr(scheduler, "add_job"):
        return False

    try:
        # Remove existing job if it exists
        job_id_str = _scheduler_item_id("backup", job_id)
        if scheduler.get_job(job_id_str):
            scheduler.remove_job(job_id_str)
            _log_event("job_removed", job_id=job_id)

        if not enabled:
            _log_event("job_disabled", job_id=job_id)
            return True

        # Parse and validate new cron
        trigger = CronTrigger.from_crontab(schedule_cron)

        # Add new job
        scheduler.add_job(
            func=scheduled_dispatch,
            trigger=trigger,
            id=job_id_str,
            name=f"Job {job_id}",
            replace_existing=True,
            kwargs={"kind": "backup", "job_id": job_id},
            max_instances=1,
        )

        _log_event("job_rescheduled", job_id=job_id, schedule_cron=schedule_cron)
        return True

    except Exception:
        _log_event("job_reschedule_failed", job_id=job_id, schedule_cron=schedule_cron)
        return False


def remove_job(job_id: int) -> bool:
    """Remove a job from the scheduler."""
    scheduler = get_scheduler()
    if not hasattr(scheduler, "remove_job"):
        return False

    try:
        job_id_str = _scheduler_item_id("backup", job_id)
        if scheduler.get_job(job_id_str):
            scheduler.remove_job(job_id_str)
            _log_event("job_removed", job_id=job_id)
            return True
        return False
    except Exception:
        _log_event("job_remove_failed", job_id=job_id)
        return False


def get_scheduler_jobs() -> list[dict]:
    """Get list of currently scheduled jobs for debugging."""
    scheduler = get_scheduler()
    if not hasattr(scheduler, "get_jobs"):
        return []

    try:
        jobs = []
        for job in scheduler.get_jobs():
            jobs.append(
                {
                    "id": job.id,
                    "name": job.name,
                    "next_run_time": str(job.next_run_time) if job.next_run_time else None,
                    "trigger": str(job.trigger),
                }
            )
        return jobs
    except Exception:
        return []
