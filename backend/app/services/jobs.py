from __future__ import annotations

import logging
import queue
import threading
import time as _time
from datetime import datetime, timezone
from typing import Any, Callable, List, Literal, Optional
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger  # type: ignore[import-untyped]
from sqlalchemy.orm import Session

from app.domain.enums import RunStatus
from app.models import Job as JobModel
from app.models import Run as RunModel
from app.models import Tag as TagModel
from app.models import Target as TargetModel
from app.models import TargetTag as TargetTagModel
from app.models import (
    validate_cron_expression,
)
from app.primary.exporter import Source
from app.schemas import UpcomingJob
from app.schemas.settings import normalize_retention_policy_json

ACTIVE_RUN_STATES = (RunStatus.QUEUED, RunStatus.RUNNING)


class PilotConflict(Exception):
    """A mutable job or tag no longer matches the fixture's fixed binding."""


def pilot_binding(db: Session) -> tuple[int, int] | None:
    # The isolated catalog supplies only two trusted IDs to the console.
    return db.get_bind().get_execution_options().get("billing_pilot")


def job_dispatch(db: Session, job: JobModel) -> Literal["web", "worker", "blocked"]:
    targets = resolve_tag_to_targets(db, job.tag_id)
    # A source-bound export belongs to the trusted pull worker, including mixed tags.
    if any(Source.binding(t.plugin_name, t.plugin_config_json) for t in targets):
        return "blocked"
    binding = pilot_binding(db)
    if binding is None:
        return "web"
    job_id, target_id = binding
    if job.id == job_id:
        if (
            len(targets) == 1
            and targets[0].id == target_id
            and targets[0].plugin_name == "invoiceninja_composite"
        ):
            return "worker"
        return "blocked"
    if any(t.id == target_id or t.plugin_name == "invoiceninja_composite" for t in targets):
        return "blocked"
    return "web"


class JobService:
    """Business logic for Jobs.

    Provides CRUD convenience, upcoming-time computation, and manual run trigger.
    """

    def __init__(self, db: Session) -> None:
        self.db = db

    # CRUD
    def list(self) -> List[JobModel]:
        """List active (non-archived) jobs."""
        return list(self.db.query(JobModel).filter(JobModel.archived_at.is_(None)).all())

    def get(self, job_id: int) -> Optional[JobModel]:
        job = self.db.get(JobModel, job_id)
        if job is None or job.archived_at is not None:
            return None
        return job

    def create(
        self,
        *,
        tag_id: int,
        name: str,
        schedule_cron: str,
        enabled: bool = True,
        retention_policy_json: Optional[str] = None,
    ) -> JobModel:
        # Validate tag exists
        tag = self.db.get(TagModel, tag_id)
        if tag is None:
            raise KeyError("tag_not_found")
        # Validate cron
        validate_cron_expression(schedule_cron)
        job = JobModel(
            tag_id=tag_id,
            name=name,
            schedule_cron=schedule_cron,
            enabled=enabled,
            retention_policy_json=normalize_retention_policy_json(retention_policy_json),
        )
        if job_dispatch(self.db, job) == "blocked":
            raise PilotConflict
        self.db.add(job)
        self.db.commit()
        self.db.refresh(job)

        # Add to scheduler if enabled
        if job.enabled:
            try:
                from app.core.scheduler import reschedule_job

                reschedule_job(job.id, job.schedule_cron, job.enabled)
            except Exception:
                # Log but don't fail the create if scheduler update fails
                pass

        return job

    def update(self, job_id: int, **fields: object) -> JobModel:
        job = self.get(job_id)
        if job is None:
            raise KeyError("job_not_found")
        # Field validations
        if "tag_id" in fields:
            tag_id_val = int(str(fields["tag_id"]))
            tag = self.db.get(TagModel, tag_id_val)
            if tag is None:
                raise KeyError("tag_not_found")
        if "schedule_cron" in fields:
            validate_cron_expression(str(fields["schedule_cron"]))
            binding = pilot_binding(self.db)
            if binding and binding[0] == job.id:
                CronTrigger.from_crontab(str(fields["schedule_cron"]), timezone=timezone.utc)
        if "retention_policy_json" in fields:
            fields["retention_policy_json"] = normalize_retention_policy_json(
                fields["retention_policy_json"]  # type: ignore[arg-type]
            )

        # Store old values for scheduler update
        old_enabled = job.enabled
        old_cron = job.schedule_cron
        old_tag = job.tag_id

        for key, value in fields.items():
            setattr(job, key, value)
        owner = job_dispatch(self.db, job)
        if owner == "blocked" and (old_tag != job.tag_id or fields.get("enabled")):
            raise PilotConflict
        self.db.add(job)
        self.db.commit()
        self.db.refresh(job)

        # Update scheduler if schedule or enabled status changed
        if owner == "web" and (
            ("schedule_cron" in fields and fields["schedule_cron"] != old_cron)
            or ("enabled" in fields and fields["enabled"] != old_enabled)
        ):
            try:
                from app.core.scheduler import reschedule_job

                reschedule_job(job_id, job.schedule_cron, job.enabled)
            except Exception:
                # Log but don't fail the update if scheduler update fails
                pass

        return job

    def delete(self, job_id: int) -> None:
        job = self.get(job_id)
        if job is None:
            raise KeyError("job_not_found")

        archived_job_id = int(job.id)
        job.enabled = False
        job.archived_at = datetime.now(timezone.utc)
        self.db.add(job)
        self.db.commit()

        # Remove from scheduler after archival is committed
        binding = pilot_binding(self.db)
        if binding and binding[0] == archived_job_id:
            return
        try:
            from app.core.scheduler import remove_job

            remove_job(archived_job_id)
        except Exception:
            # Log but don't fail the archive if scheduler update fails
            pass

    # Domain logic
    def upcoming(self, *, limit: int = 10, tz_name: str = "Asia/Singapore") -> List[UpcomingJob]:
        tz = ZoneInfo(tz_name)
        now = datetime.now(tz)
        rows = (
            self.db.query(JobModel)
            .filter(JobModel.enabled.is_(True), JobModel.archived_at.is_(None))
            .all()
        )
        results: list[UpcomingJob] = []
        for job in rows:
            try:
                owner = job_dispatch(self.db, job)
                if owner == "blocked":
                    continue
                trigger = CronTrigger.from_crontab(
                    job.schedule_cron, timezone=timezone.utc if owner == "worker" else tz
                )
                next_time = trigger.get_next_fire_time(previous_fire_time=None, now=now)
                if next_time is None:
                    continue
                results.append(
                    UpcomingJob(
                        job_id=job.id,
                        name=job.name,
                        next_run_at=next_time,
                    )
                )
            except Exception:
                continue
        results.sort(key=lambda r: r.next_run_at)
        return results[:limit]

    def run_now(self, job_id: int, *, triggered_by: str = "manual_api") -> RunModel:
        # Execute via scheduler path to ensure plugin behavior and failure handling are consistent.
        job = self.get(job_id)
        if job is None:
            raise ValueError("Job not found")
        from app.core.scheduler import trigger_job_async

        return trigger_job_async(self.db, job_id=job.id, triggered_by=triggered_by)


_log = logging.getLogger(__name__)
_job_locks: dict[int, threading.Lock] = {}
_job_locks_guard = threading.Lock()


def _get_job_lock(job_id: int) -> threading.Lock:
    with _job_locks_guard:
        lk = _job_locks.get(job_id)
        if lk is None:
            lk = threading.Lock()
            _job_locks[job_id] = lk
        return lk


def resolve_tag_to_targets(db: Session, tag_id: int) -> List[TargetModel]:
    """Return distinct active targets that currently have the given tag via any origin."""
    q = (
        db.query(TargetModel)
        .join(TargetTagModel, TargetTagModel.target_id == TargetModel.id)
        .filter(TargetTagModel.tag_id == tag_id, TargetModel.archived_at.is_(None))
    )
    seen: set[int] = set()
    result: list[TargetModel] = []
    for t in q.all():
        if t.id not in seen:
            seen.add(int(t.id))
            result.append(t)
    return result


def run_job_for_tag(
    db: Session,
    job_id: int,
    tag_id: int,
    *,
    runner: Callable[[int], Any],
    max_concurrency: int = 5,
    no_overlap: bool = True,
    max_retries: int = 1,
    sleep_fn: Callable[[float], None] = _time.sleep,
    backoff_base: float = 0.05,
    on_started: Optional[Callable[[], None]] = None,
) -> dict:
    """Execute a job for all current targets under a tag with bounded concurrency and retries."""
    lock = _get_job_lock(job_id)
    acquired = lock.acquire(blocking=False) if no_overlap else lock.acquire(blocking=True)
    if not acquired:
        _log.info(
            "job_run_skip_overlap | job_id=%s",
            job_id,
            extra={"event": "job_run_skip_overlap", "job_id": job_id},
        )
        return {"started": False, "reason": "overlap", "results": []}
    try:
        if on_started is not None:
            on_started()
        _log.info(
            "job_run_start | job_id=%s tag_id=%s",
            job_id,
            tag_id,
            extra={"event": "job_run_start", "job_id": job_id, "tag_id": tag_id},
        )
        target_ids = [int(target.id) for target in resolve_tag_to_targets(db, tag_id)]
        if max_concurrency < 1:
            max_concurrency = 1
        work: "queue.Queue[int]" = queue.Queue()
        for target_id in target_ids:
            work.put(target_id)
        results_lock = threading.Lock()
        results: list[dict] = []

        def worker() -> None:
            while True:
                try:
                    target_id = work.get_nowait()
                except queue.Empty:
                    break
                status = "failed"
                last_err: Optional[BaseException] = None
                artifact_path: Optional[str] = None
                for attempt in range(0, max_retries + 1):
                    try:
                        res = runner(target_id)
                        if not isinstance(res, dict) or "status" not in res:
                            status = "failed"
                            last_err = RuntimeError("Runner returned no explicit status")
                        else:
                            status = str(res["status"])
                            ap = res.get("artifact_path")
                            if isinstance(ap, str):
                                artifact_path = ap
                            if status == "success":
                                last_err = None
                                break
                            last_err = RuntimeError(
                                str(res.get("error") or "Runner reported failure")
                            )
                    except BaseException as exc:  # noqa: BLE001
                        last_err = exc
                        status = "failed"

                    if attempt < max_retries:
                        sleep_fn(max(backoff_base * (2**attempt), 0.0))
                    else:
                        break
                with results_lock:
                    results.append(
                        {
                            "target_id": target_id,
                            "status": status,
                            "error": str(last_err) if last_err else None,
                            "artifact_path": artifact_path,
                        }
                    )
                work.task_done()

        threads: list[threading.Thread] = []
        for _ in range(min(len(target_ids), max_concurrency)):
            th = threading.Thread(target=worker, daemon=True)
            threads.append(th)
            th.start()
        for th in threads:
            th.join()
        _log.info(
            "job_run_done | job_id=%s target_count=%s",
            job_id,
            len(target_ids),
            extra={"event": "job_run_done", "job_id": job_id, "target_count": len(target_ids)},
        )
        summary = {"started": True, "results": results}
        if not target_ids:
            summary["reason"] = "no_targets"
        return summary
    finally:
        if acquired:
            try:
                lock.release()
            except Exception:
                pass
