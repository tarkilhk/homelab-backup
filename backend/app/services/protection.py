from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.capture import Failure
from app.domain.enums import (
    ProtectionGapReason,
    RunOperation,
    RunStatus,
    TargetRunOperation,
    TargetRunStatus,
)
from app.models import Job, Run, Tag, Target, TargetRun, TargetTag
from app.primary.exporter import ExportReceipt, Source
from app.primary.manifest import MAX_BYTES, Digest
from app.schemas.protection import (
    BackupAttemptSummary,
    CoveringJobSummary,
    TargetProtectionSummary,
    ValidatedBackupSummary,
)
from app.services.jobs import job_dispatch
from app.services.storage import (
    RepositoryObservation,
    effective_observation_status,
    load_observation,
)

DEFAULT_MAX_ACTIVE_RUN_SECONDS = 6 * 3600
_MAX_EXPECTED_TARGETS_BYTES = 1024 * 1024
_UNSET = object()
_BILLING = "invoiceninja_composite"
_WORK_PLUGINS = {
    "invoiceninja",
    _BILLING,
    "calcom",
    "gitea",
    "hindsight",
    "sftpgo",
    "speakr",
    "monica",
    "standard_notes",
    "paperless",
}
_SAFE_FAILURES = {
    *Failure,
    "Billing publication requires reconciliation",
    "Billing capture failed",
    "Interrupted by worker restart",
    "Remote backup unconfirmed",
}


class _BillingReceipt(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    repository: Digest
    snapshot_id: Digest
    cut: str
    key_versions: tuple[Annotated[str, Field(pattern=r"^app-[0-9a-f]{64}$")]]


@dataclass(frozen=True)
class ExpectedTargetStatus:
    slug: str
    present: bool
    protected: bool
    stale: bool


@dataclass(frozen=True)
class ExpectedTargetsReport:
    configured: bool
    valid: bool
    items: tuple[ExpectedTargetStatus, ...]
    error: str | None = None


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _max_active_run_age() -> timedelta:
    raw = os.environ.get("HB_STALE_RUN_SECONDS", "").strip()
    if raw:
        try:
            seconds = float(raw)
            if seconds > 0:
                return timedelta(seconds=seconds)
        except ValueError:
            pass
    return timedelta(seconds=DEFAULT_MAX_ACTIVE_RUN_SECONDS)


def _next_fire(job: Job, *, after: datetime, tz: ZoneInfo) -> datetime | None:
    trigger = CronTrigger.from_crontab(cast(str, job.schedule_cron), timezone=tz)
    local_after = _aware_utc(after).astimezone(tz)
    return cast(
        datetime | None,
        trigger.get_next_fire_time(previous_fire_time=None, now=local_after),
    )


def _same_source(row: TargetRun, source: Source) -> bool:
    try:
        identity = json.loads(row.source_identity_json or "{}")
    except (ValueError, RecursionError):
        return False
    return isinstance(identity, dict) and identity.get("source") == source.model_dump(mode="json")


def _export_time(
    attempt: TargetRun, now: datetime, *, billing: bool, source: Source | None
) -> datetime | None:
    if (
        attempt.status != TargetRunStatus.SUCCESS.value
        or attempt.finished_at is None
        or not _aware_utc(attempt.started_at) <= _aware_utc(attempt.finished_at) <= now
        or attempt.artifact_bytes is None
        or attempt.artifact_bytes <= 0
        or not re.fullmatch(r"[0-9a-f]{64}", attempt.sha256 or "")
        or attempt.expired_at is not None
        or attempt.deletion_intent is not None
    ):
        return None
    finished = _aware_utc(attempt.finished_at)
    if not billing and source is None:
        return finished if attempt.artifact_path else None

    # Reconciliation can verify a snapshot cut before this attempt started.
    if attempt.artifact_path is not None or attempt.artifact_bytes > MAX_BYTES:
        return None
    try:
        UUID(attempt.generation_id or "")
        raw = attempt.source_identity_json or ""
        if source is not None:
            receipt = ExportReceipt.model_validate_json(raw)
            if receipt.source != source:
                return None
            cut = datetime.fromisoformat(receipt.cut)
        else:
            cut = datetime.fromisoformat(_BillingReceipt.model_validate_json(raw).cut)
    except ValueError:
        return None
    if cut.utcoffset() != timedelta(0) or cut > finished:
        return None
    return _aware_utc(cut)


def _next_action_for(evidence_status: str, gap_reason: ProtectionGapReason | None) -> str | None:
    storage_actions = {
        "never_observed": "Wait for the background storage observer to complete its first scan.",
        "stale": "Check that the background storage observer is running and updating state.",
        "absent": "Mount the backup repository at /backups with a valid .hb-repository-id file.",
        "wrong": "Verify HB_REPOSITORY_ID matches the plain .hb-repository-id file in /backups.",
        "unreadable": "Restore read permissions on /backups and wait for the next storage observation.",
        "timeout": "Check for a hung or slow storage mount on /backups.",
        "error": "Inspect storage observer logs and verify /backups health.",
        "read_only": "Remount /backups read-write before the next backup run.",
        "full": "Free space on /backups before the next backup run.",
    }
    if evidence_status in storage_actions:
        return storage_actions[evidence_status]
    if gap_reason is ProtectionGapReason.NOT_SCHEDULED:
        return "Assign an enabled backup job to this target."
    if gap_reason is ProtectionGapReason.NEVER_SUCCEEDED:
        return "Run and verify an initial backup for this target."
    if gap_reason is ProtectionGapReason.SCHEDULED_BACKUP_MISSING:
        return "Investigate the missed or failed scheduled backup run."
    if gap_reason is ProtectionGapReason.EVIDENCE_UNAVAILABLE:
        return "Verify /backups availability and wait for the next storage observation."
    return None


def load_expected_target_slugs() -> tuple[bool, bool, tuple[str, ...], str | None]:
    """Load explicit expected target slugs from HB_EXPECTED_TARGETS_FILE.

    Returns (configured, valid, slugs, error_code).
    """
    raw_path = os.environ.get("HB_EXPECTED_TARGETS_FILE", "").strip()
    if not raw_path:
        return False, True, (), None
    path = Path(raw_path)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags)
    except OSError:
        return True, False, (), "unreadable"
    try:
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_size <= 0
                or info.st_size > _MAX_EXPECTED_TARGETS_BYTES
            ):
                return True, False, (), "invalid"
            data = json.loads(handle.read(_MAX_EXPECTED_TARGETS_BYTES + 1).decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return True, False, (), "invalid"

    if not isinstance(data, list):
        return True, False, (), "invalid"

    slugs: list[str] = []
    seen: set[str] = set()
    for item in data:
        if (
            not isinstance(item, str)
            or not item
            or item.strip() != item
            or not item.isprintable()
            or any(ch in item for ch in "\r\n")
        ):
            return True, False, (), "invalid"
        if item not in seen:
            seen.add(item)
            slugs.append(item)
    return True, True, tuple(slugs), None


class ProtectionSummaryService:
    """Derive target protection facts from schedules, the execution ledger, and cached observation."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def list_targets(
        self,
        *,
        now: datetime | None = None,
        tz_name: str = "Asia/Singapore",
        observation: RepositoryObservation | None | object = _UNSET,
        state_path: Path | None = None,
        max_observation_age_seconds: float | None = None,
    ) -> list[TargetProtectionSummary]:
        observed_now = _aware_utc(now or datetime.now(timezone.utc))
        tz = ZoneInfo(tz_name)
        cached_obs: RepositoryObservation | None = (
            load_observation(state_path=state_path)
            if observation is _UNSET
            else cast(RepositoryObservation | None, observation)
        )
        evidence_status, is_fresh = effective_observation_status(
            cached_obs,
            now=observed_now,
            max_age_seconds=max_observation_age_seconds,
        )
        observation_time = _aware_utc(cached_obs.observed_at) if cached_obs is not None else None
        if observation_time is not None and observation_time > observed_now:
            evidence_status = "stale"
        evidence_usable = bool(
            cached_obs is not None
            and is_fresh
            and cached_obs.repository_identity_ok
            and cached_obs.scan_complete
            and evidence_status in {"ok", "read_only", "full"}
        )
        verified_ids = (
            frozenset(cached_obs.verified_target_run_ids)
            if evidence_usable and cached_obs is not None
            else frozenset()
        )
        rejected_ids = (
            frozenset(cached_obs.unverified_target_run_ids)
            if evidence_usable and cached_obs is not None
            else frozenset()
        )
        verified_ids = verified_ids - rejected_ids
        work_ids = {
            target_id
            for (target_id,) in self.db.query(TargetTag.target_id)
            .join(Tag, Tag.id == TargetTag.tag_id)
            .filter(Tag.slug == "work", TargetTag.origin.in_(("DIRECT", "GROUP")))
        }
        targets = (
            self.db.query(Target)
            .filter(Target.archived_at.is_(None))
            .order_by(Target.name, Target.id)
            .all()
        )
        summaries = [
            self._summarize(
                target,
                work=target.id in work_ids or target.plugin_name in _WORK_PLUGINS,
                now=observed_now,
                tz=tz,
                evidence_usable=evidence_usable,
                evidence_status=evidence_status,
                observed_at=observation_time,
                verified_ids=verified_ids,
                rejected_ids=rejected_ids,
            )
            for target in targets
        ]
        return sorted(summaries, key=lambda item: not item.work)

    def evaluate_expected_targets(
        self, summaries: list[TargetProtectionSummary]
    ) -> ExpectedTargetsReport:
        configured, valid, slugs, error = load_expected_target_slugs()
        if not configured or not valid:
            return ExpectedTargetsReport(
                configured=configured,
                valid=valid,
                items=(),
                error=error,
            )
        by_slug = {summary.target_slug: summary for summary in summaries}
        items: list[ExpectedTargetStatus] = []
        for slug in slugs:
            summary = by_slug.get(slug)
            present = summary is not None
            protected = bool(
                summary is not None
                and summary.gap_reason is None
                and summary.latest_success is not None
            )
            items.append(
                ExpectedTargetStatus(
                    slug=slug,
                    present=present,
                    protected=protected,
                    stale=not protected,
                )
            )
        return ExpectedTargetsReport(
            configured=True,
            valid=True,
            items=tuple(items),
            error=None,
        )

    def count_stale_running_runs(self, *, now: datetime | None = None) -> int:
        current = _aware_utc(now or datetime.now(timezone.utc))
        max_age = _max_active_run_age()
        running_runs = (
            self.db.query(Run)
            .filter(
                Run.operation == RunOperation.BACKUP.value,
                Run.status == RunStatus.RUNNING.value,
            )
            .all()
        )
        return sum(1 for run in running_runs if (current - _aware_utc(run.started_at)) > max_age)

    def _covering_jobs(self, target_id: int) -> list[Job]:
        return list(
            self.db.query(Job)
            .join(TargetTag, TargetTag.tag_id == Job.tag_id)
            .filter(
                TargetTag.target_id == target_id,
                Job.enabled.is_(True),
                Job.archived_at.is_(None),
            )
            .distinct()
            .order_by(Job.id)
            .all()
        )

    def _attempts(self, target_id: int) -> list[TargetRun]:
        return list(
            self.db.query(TargetRun)
            .filter(
                TargetRun.target_id == target_id,
                TargetRun.operation == TargetRunOperation.BACKUP.value,
            )
            .order_by(TargetRun.started_at.desc(), TargetRun.id.desc())
            .all()
        )

    def _summarize(
        self,
        target: Target,
        *,
        work: bool,
        now: datetime,
        tz: ZoneInfo,
        evidence_usable: bool,
        evidence_status: str,
        observed_at: datetime | None,
        verified_ids: frozenset[int],
        rejected_ids: frozenset[int],
    ) -> TargetProtectionSummary:
        jobs = []
        for job in self._covering_jobs(int(target.id)):
            dispatch = job_dispatch(self.db, job)
            if dispatch == "blocked":
                continue
            if dispatch == "worker":
                tz = ZoneInfo("UTC")
            jobs.append(job)
        billing = target.plugin_name == _BILLING
        source = Source.binding(target.plugin_name, target.plugin_config_json)
        encrypted = billing or source is not None
        attempts = self._attempts(int(target.id))
        if source is not None:
            attempts = [row for row in attempts if _same_source(row, source)]
        # A busy retry must not hide the failure which prompted it. The
        # latest successful retry is authoritative for a recovered run.
        priority = {"success": 3, "failed": 2, "running": 1, "skipped": 0}
        outcomes: dict[int, TargetRun] = {}
        for row in attempts:
            prior = outcomes.get(row.run_id)
            if prior is None or priority.get(row.status, 0) > priority.get(prior.status, 0):
                outcomes[row.run_id] = row
        latest_attempt = next(iter(outcomes.values()), None)
        exports = [
            (point, row.id, row)
            for row in attempts
            if (point := _export_time(row, now, billing=billing, source=source)) is not None
        ]
        latest_export_at, export_id = max(
            ((point, row_id) for point, row_id, _ in exports), default=(None, None)
        )
        rejected = not encrypted and export_id in rejected_ids
        latest_verified_at, verified_id, verified = max(
            (
                (point, row_id, row)
                for point, row_id, row in exports
                if encrypted
                or (row_id in verified_ids and observed_at is not None and point <= observed_at)
            ),
            default=(None, None, None),
        )
        tests = {
            row_id: _aware_utc(row.proven_at)
            for _, row_id, row in exports
            if row.proven_at is not None
            and row.finished_at is not None
            and _aware_utc(row.finished_at) <= _aware_utc(row.proven_at) <= now
        }
        last_restore_test_at, restored_id = max(
            ((tested, row_id) for row_id, tested in tests.items()),
            default=(None, None),
        )
        # The file observer cannot attest to current encrypted snapshot availability.
        verification_time = observed_at if verified is not None else None
        successful_attempt = verified
        if encrypted:
            evidence_usable = False
            evidence_status = "receipt_only" if verified is not None else "never_observed"
            observed_at = None
            successful_attempt = None
            if verified is not None and verified.finished_at is not None:
                verification_time = _aware_utc(verified.finished_at)

        job_summaries: list[CoveringJobSummary] = []
        for job in jobs:
            next_run = _next_fire(job, after=now, tz=tz)
            if next_run is None:
                continue
            job_summaries.append(
                CoveringJobSummary(
                    job_id=int(job.id),
                    name=cast(str, job.name),
                    schedule_cron=cast(str, job.schedule_cron),
                    next_run_at=next_run,
                )
            )
        next_run_at = min((job.next_run_at for job in job_summaries), default=None)

        latest_attempt_summary = None
        if latest_attempt is not None:
            latest_attempt_summary = BackupAttemptSummary(
                run_id=int(latest_attempt.run_id),
                target_run_id=int(latest_attempt.id),
                started_at=_aware_utc(cast(datetime, latest_attempt.started_at)),
                finished_at=(
                    _aware_utc(cast(datetime, latest_attempt.finished_at))
                    if latest_attempt.finished_at is not None
                    else None
                ),
                status=cast(str, latest_attempt.status),
                message=(
                    latest_attempt.message
                    if latest_attempt.status == TargetRunStatus.FAILED
                    and latest_attempt.message in _SAFE_FAILURES
                    else None
                ),
            )

        latest_success_summary = None
        if successful_attempt is not None:
            finished_at = _aware_utc(cast(datetime, successful_attempt.finished_at))
            latest_success_summary = ValidatedBackupSummary(
                run_id=int(successful_attempt.run_id),
                target_run_id=int(successful_attempt.id),
                finished_at=finished_at,
                artifact_path=str(successful_attempt.artifact_path),
                artifact_bytes=cast(int, successful_attempt.artifact_bytes),
                sha256=str(successful_attempt.sha256),
                age_seconds=max((now - finished_at).total_seconds(), 0.0),
            )

        gap_reason: ProtectionGapReason | None
        if not jobs:
            gap_reason = ProtectionGapReason.NOT_SCHEDULED
        elif not evidence_usable:
            gap_reason = ProtectionGapReason.EVIDENCE_UNAVAILABLE
        elif successful_attempt is None:
            gap_reason = ProtectionGapReason.NEVER_SUCCEEDED
        elif self._scheduled_backup_is_missing(
            jobs,
            successful_attempt=successful_attempt,
            now=now,
            tz=tz,
        ):
            gap_reason = ProtectionGapReason.SCHEDULED_BACKUP_MISSING
        else:
            gap_reason = None

        next_action = _next_action_for(evidence_status, gap_reason)
        if rejected:
            next_action = (
                "Inspect the copy that failed verification and retain the last verified backup."
            )
        if billing:
            next_action = (
                "Check the billing worker's schedule and target binding."
                if not jobs
                else "Check the billing worker and verify the snapshot in the encrypted repository."
            )
        if source is not None:
            next_action = "Check the source binding and verify the selected encrypted snapshot."
        return TargetProtectionSummary(
            target_id=int(target.id),
            target_name=cast(str, target.name),
            target_slug=cast(str, target.slug),
            plugin_name=cast(str | None, target.plugin_name),
            work=work,
            covering_jobs=job_summaries,
            latest_attempt=latest_attempt_summary,
            latest_success=latest_success_summary,
            latest_export_at=latest_export_at,
            latest_export_rejected=rejected,
            verified_backup_tested_at=tests.get(verified_id) if verified_id else None,
            latest_verified_at=latest_verified_at,
            latest_verified_target_run_id=verified_id,
            last_verification_at=verification_time,
            last_restore_test_at=last_restore_test_at,
            last_restore_target_run_id=restored_id,
            next_run_at=next_run_at,
            consecutive_failures=self._consecutive_failures(list(outcomes.values())),
            gap_reason=gap_reason,
            evidence_status=evidence_status,
            observed_at=observed_at,
            next_action=next_action,
        )

    @staticmethod
    def _consecutive_failures(attempts: list[TargetRun]) -> int:
        failures = 0
        for attempt in attempts:
            if attempt.status == TargetRunStatus.RUNNING.value:
                continue
            if attempt.status == TargetRunStatus.FAILED.value:
                failures += 1
                continue
            if attempt.status == TargetRunStatus.SUCCESS.value:
                break
        return failures

    def _scheduled_backup_is_missing(
        self,
        jobs: list[Job],
        *,
        successful_attempt: TargetRun,
        now: datetime,
        tz: ZoneInfo,
    ) -> bool:
        success_at = _aware_utc(cast(datetime, successful_attempt.finished_at))
        due_times: list[datetime] = []
        for job in jobs:
            created_at = _aware_utc(cast(datetime, job.created_at))
            anchor = max(success_at, created_at) + timedelta(microseconds=1)
            due_at = _next_fire(job, after=anchor, tz=tz)
            if due_at is not None and due_at <= now.astimezone(tz):
                due_times.append(_aware_utc(due_at))
        if not due_times:
            return False

        max_age = _max_active_run_age()
        active_runs = (
            self.db.query(Run)
            .filter(
                Run.job_id.in_([int(job.id) for job in jobs]),
                Run.operation == RunOperation.BACKUP.value,
                Run.status == RunStatus.RUNNING.value,
            )
            .all()
        )
        for run in active_runs:
            age = now - _aware_utc(run.started_at)
            if timedelta(minutes=-5) <= age <= max_age:
                return False
        return True
