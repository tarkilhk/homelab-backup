"""Local billing pilot. Only a trusted fixture can supply source access."""

from __future__ import annotations

import fcntl
import json
import os
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid4

from apscheduler.schedulers.background import BackgroundScheduler  # type: ignore[import-untyped]
from apscheduler.triggers.cron import CronTrigger  # type: ignore[import-untyped]
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core.scheduler import scheduled_tick_with_session
from app.models import Job, Run, Target, TargetRun

from .artifacts import cleanup_abandoned
from .billing import IMAGES, capture, lab_plan
from .manifest import Manifest
from .reader import inspect_snapshot, verify_members
from .restic import Store


class BillingSource(Protocol):
    def drain(self) -> AbstractContextManager[None]: ...
    def check(self) -> bool: ...
    def dump(self) -> bytes: ...
    def files(self) -> tuple[Path, Path]: ...


def heartbeat(directory: Path) -> None:
    fd = os.open(directory / "scheduler.heartbeat", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.utime(fd)
    finally:
        os.close(fd)


@dataclass
class BillingPilot:
    engine: Engine
    job_id: int
    target_id: int
    store: Store
    source: BillingSource
    key: bytes = field(repr=False)
    scratch: Path
    marker: UUID

    def scheduler(self, state_dir: Path) -> BackgroundScheduler:
        """No web startup hook. Only this job and heartbeat, never maintenance."""
        with Session(self.engine) as db:
            job = db.get(Job, self.job_id)
            if not job or not job.enabled or job.archived_at:
                raise ValueError("Billing schedule unavailable")
            trigger = CronTrigger.from_crontab(job.schedule_cron, timezone=timezone.utc)
        timer = BackgroundScheduler(timezone=timezone.utc)
        timer.add_job(self.tick, trigger, id="billing", max_instances=1, coalesce=True)
        timer.add_job(
            heartbeat,
            "interval",
            seconds=60,
            args=[state_dir],
            id="heartbeat",
            next_run_time=datetime.now(timezone.utc),
        )
        return timer

    def tick(self) -> dict:
        # One local schedule owner, including when two processes overlap on restart.
        with (self.scratch / ".hb-scratch-id").open("rb") as lock, Session(self.engine) as db:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if lock.read(64) != str(self.marker).encode():
                raise ValueError("Unexpected pilot scratch")
            # The inherited lease excludes any prior restic process before we
            # reconcile SQLite attempts or inspect its private staging directory.
            for run in db.query(Run).filter_by(job_id=self.job_id, status="running"):
                for row in run.target_runs:
                    if row.status == "running":
                        row.status = "failed"
                        row.finished_at = datetime.now(timezone.utc)
                        row.message = "Interrupted by worker restart"
                run.status = "failed"
                run.finished_at = datetime.now(timezone.utc)
                run.message = "Interrupted by worker restart"
            db.commit()
            return scheduled_tick_with_session(
                db, self.job_id, billing_runner=partial(self._run, lease_fd=lock.fileno())
            )

    def _run(self, db: Session, run: Run, target_id: int, *, lease_fd: int) -> dict:
        target = db.get(Target, target_id)
        if (
            target_id != self.target_id
            or not target
            or target.archived_at
            or target.plugin_name != "invoiceninja_composite"
        ):
            return {"target_id": target_id, "status": "failed", "error": "Unexpected target"}
        pending = (
            db.query(TargetRun)
            .filter_by(target_id=target_id)
            .filter(
                TargetRun.generation_id.is_not(None),
                TargetRun.artifact_path.is_(None),
            )
            .order_by(TargetRun.id.desc())
            .first()
        )
        row = TargetRun(run_id=run.id, target_id=target_id, status="running")
        db.add(row)
        db.commit()
        try:
            self.store.check_identity()
            recovered = None
            if pending is not None and pending.status != "success":
                recovered = self._reconcile(pending)
                pending.message = "Reconciled publication" if recovered else "Publication absent"
            if recovered:
                sid, manifest = recovered
            else:
                with capture(
                    lab_plan(self.key),
                    self.scratch,
                    self.marker,
                    uuid4(),
                    self.key,
                    IMAGES,
                    "local",
                    self.source.drain,
                    self.source.dump,
                    self.source.files,
                    self.source.check,
                ) as (root, manifest):
                    row.generation_id = str(manifest.capture_id)
                    row.sha256 = manifest.digest
                    row.source_identity_json = json.dumps({"repository": self.store.repository_id})
                    db.commit()  # intent survives loss of the commit acknowledgement
                    self.store.check_identity()
                    sid = self.store.commit(root, lease_fd=lease_fd)
                    read = lambda path, limit: self.store.read(sid, path, limit)
                    if inspect_snapshot(lab_plan(self.key), read) != manifest:
                        raise ValueError("Wrong snapshot")
                    verify_members(manifest, read)
            self.store.check_identity()
            row.generation_id = str(manifest.capture_id)
            row.sha256 = manifest.digest
            row.artifact_bytes = sum(m.size_bytes for m in manifest.members)
            row.source_identity_json = json.dumps(
                {
                    "repository": self.store.repository_id,
                    "snapshot_id": sid,
                    "cut": manifest.cut_time.isoformat(),
                    "key_versions": manifest.key_versions,
                }
            )
            row.status = "success"
            row.message = (
                "Reconciled and verified prior capture" if recovered else "Verified billing capture"
            )
        except Exception:
            db.rollback()
            row.status = "failed"
            row.message = (
                "Billing publication requires reconciliation"
                if row.generation_id
                else "Billing capture failed"
            )
        row.finished_at = datetime.now(timezone.utc)
        db.commit()
        return {
            "target_id": target_id,
            "status": row.status,
            "error": None if row.status == "success" else row.message,
        }

    def _reconcile(self, pending: TargetRun) -> tuple[str, Manifest] | None:
        if (
            json.loads(pending.source_identity_json or "{}").get("repository")
            != self.store.repository_id
        ):
            raise ValueError("Repository changed")
        if pending.generation_id and (self.scratch / str(UUID(pending.generation_id))).exists():
            cleanup_abandoned(
                self.scratch, scratch_id=self.marker, capture_id=UUID(pending.generation_id)
            )
        match = None
        for sid in self.store.snapshots():
            raw = self.store.read(sid, "manifest.json", 1024 * 1024)
            if str(Manifest.model_validate_json(raw).capture_id) != pending.generation_id:
                continue
            manifest = Manifest.decode(raw, lab_plan(self.key))
            if manifest.digest != pending.sha256 or match:
                raise ValueError("Ambiguous publication")
            verify_members(manifest, lambda name, limit: self.store.read(sid, name, limit))
            match = (sid, manifest)
        return match
