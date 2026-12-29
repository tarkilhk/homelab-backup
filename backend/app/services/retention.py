"""Plan and journal expiry under the same lock as capture."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import threading
import time
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger  # type: ignore[import-untyped]
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.profiles import bound_source
from app.core.target_locks import get_target_operation_lock
from app.models import Job as JobModel
from app.models import Settings as SettingsModel
from app.models import Target, TargetTag
from app.models.runs import TargetRun as TargetRunModel
from app.schemas.settings import RetentionPolicy
from app.services.expiry import expire, inspect_copy, recheck_copy, reconcile

# Server timezone for bucket computation (matches scheduler)
SERVER_TZ = ZoneInfo("Asia/Singapore")


def _parse_retention_policy(policy_json: Optional[str]) -> Optional[Dict[str, Any]]:
    """Parse a retention policy JSON string into a dict.

    Returns None if policy_json is None/empty or invalid.
    """
    if not policy_json:
        return None
    try:
        policy = RetentionPolicy.model_validate_json(policy_json)
        return policy.model_dump()
    except (TypeError, ValueError):
        return None


def _get_effective_policy(db: Session, job_id: int) -> Optional[Dict[str, Any]]:
    """Get the effective retention policy for a job (job override or global).

    Returns None if no retention policy is configured (retention disabled).
    """
    # Check job-level override first
    job = db.get(JobModel, job_id)
    if job and job.retention_policy_json:
        policy = _parse_retention_policy(job.retention_policy_json)
        return policy

    # Fall back to global settings
    settings = db.query(SettingsModel).filter(SettingsModel.id == 1).first()
    if settings and settings.global_retention_policy_json:
        return _parse_retention_policy(settings.global_retention_policy_json)

    return None


def _get_bucket_key(dt: datetime, unit: str) -> Tuple[int, ...]:
    """Compute bucket key for a datetime based on unit (day/week/month/year).

    Returns a tuple that uniquely identifies the bucket.
    """
    dt_aware = _ensure_tz_aware(dt)
    local_dt = dt_aware.astimezone(SERVER_TZ)

    if unit == "day":
        return (local_dt.year, local_dt.month, local_dt.day)
    elif unit == "week":
        # ISO week: (year, week_number)
        iso_year, iso_week, _ = local_dt.isocalendar()
        return (iso_year, iso_week)
    elif unit == "month":
        return (local_dt.year, local_dt.month)
    elif unit == "year":
        return (local_dt.year,)
    else:
        # Default to day if unknown
        return (local_dt.year, local_dt.month, local_dt.day)


def _ensure_tz_aware(dt: datetime) -> datetime:
    """Ensure a datetime is timezone-aware, assuming UTC if naive."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _get_window_start(now: datetime, unit: str, window: int) -> datetime:
    """Compute the start of the retention window.

    For 'keep 1 per day for last 7 days', window=7 and we look back 7 days.
    Returns the start of the day/week/month/year (normalized to midnight/start of period).
    """
    now_aware = _ensure_tz_aware(now)
    local_now = now_aware.astimezone(SERVER_TZ)

    if unit == "day":
        # Start of day N days ago (normalize to midnight)
        target_date = (local_now - timedelta(days=window)).date()
        start = datetime.combine(target_date, datetime.min.time(), tzinfo=SERVER_TZ)
    elif unit == "week":
        # Start of week N weeks ago (normalize to start of week)
        target_time = local_now - timedelta(weeks=window)
        # Get the start of the ISO week (Monday)
        days_since_monday = target_time.weekday()
        week_start = target_time - timedelta(days=days_since_monday)
        start = week_start.replace(hour=0, minute=0, second=0, microsecond=0)
    elif unit == "month":
        # Start of month N months ago (normalize to start of month)
        # Use actual calendar months, not approximate 30-day periods
        target_year = local_now.year
        target_month = local_now.month

        # Subtract months
        for _ in range(window):
            target_month -= 1
            if target_month < 1:
                target_month = 12
                target_year -= 1

        start = datetime(target_year, target_month, 1, 0, 0, 0, 0, tzinfo=SERVER_TZ)
    elif unit == "year":
        # Start of year N years ago (normalize to start of year)
        target_year = local_now.year - window
        start = datetime(target_year, 1, 1, 0, 0, 0, 0, tzinfo=SERVER_TZ)
    else:
        # Default to day behavior
        target_date = (local_now - timedelta(days=window)).date()
        start = datetime.combine(target_date, datetime.min.time(), tzinfo=SERVER_TZ)

    return start


def _get_unit_priority(unit: str) -> int:
    """Get priority for unit ordering (lower = more granular, processed first).

    day < week < month < year
    """
    priorities = {
        "day": 1,
        "week": 2,
        "month": 3,
        "year": 4,
    }
    return priorities.get(unit, 99)


def _get_most_granular_window_end(
    granular_rules: List[Dict[str, Any]],
    now: datetime,
) -> Optional[datetime]:
    """Get the end of the most granular rule's window.

    Returns the earliest window_start among all granular rules, or None if no rules.
    This represents the cutoff point: backups newer than this are handled by
    more granular rules.
    """
    if not granular_rules:
        return None

    window_starts = []
    for rule in granular_rules:
        unit = rule.get("unit", "day")
        window = rule.get("window", 1)
        window_start = _get_window_start(now, unit, window)
        window_starts.append(window_start)

    # Return the earliest (oldest) window start - this is the cutoff
    return min(window_starts) if window_starts else None


def compute_keep_set(
    candidates: List[TargetRunModel],
    policy: Dict[str, Any],
    now: Optional[datetime] = None,
) -> Set[int]:
    """Compute which TargetRun IDs to keep based on retention policy.

    Uses hierarchical semantics: rules are processed in order of granularity
    (day < week < month < year). More granular rules are processed first, and
    less granular rules only consider backups outside the windows of more
    granular rules.

    For example:
    - Daily rule (5 days): Keep 1 per day for last 5 days
    - Monthly rule (3 months): Keep 1 per month for last 3 months, but only
      consider backups outside the 5-day daily window
    - Yearly rule (2 years): Keep 1 per year for last 2 years, but only
      consider backups outside the monthly window

    Args:
        candidates: List of TargetRun objects with artifact_path set
        policy: Parsed retention policy dict with 'rules' list
        now: Current time for window calculation (defaults to utcnow)

    Returns:
        Set of TargetRun IDs to keep
    """
    if now is None:
        now = datetime.now(SERVER_TZ)

    rules = policy.get("rules", [])
    if not rules:
        # No rules = keep everything (retention disabled)
        return {tr.id for tr in candidates}

    # Sort rules by granularity (most granular first)
    sorted_rules = sorted(rules, key=lambda r: _get_unit_priority(r.get("unit", "day")))

    keep_ids: Set[int] = set()
    processed_candidates: Set[int] = set()  # Track which candidates we've already processed

    for rule in sorted_rules:
        unit = rule.get("unit", "day")
        window = rule.get("window", 1)
        keep_per_bucket = rule.get("keep", 1)

        window_start = _get_window_start(now, unit, window)

        # Get all more granular rules (already processed)
        more_granular_rules = [
            r
            for r in sorted_rules[: sorted_rules.index(rule)]
            if _get_unit_priority(r.get("unit", "day")) < _get_unit_priority(unit)
        ]

        # For less granular rules, only consider backups older than the most granular window
        granular_cutoff = _get_most_granular_window_end(more_granular_rules, now)

        # Group candidates by bucket (only those within window and not already covered)
        buckets: Dict[Tuple[int, ...], List[TargetRunModel]] = {}
        for tr in candidates:
            if tr.started_at is None:
                continue
            if tr.id in processed_candidates:
                continue  # Skip if already kept by a more granular rule

            # Ensure timezone-aware comparison
            tr_started = _ensure_tz_aware(tr.started_at)

            # Check if within this rule's window
            if tr_started < window_start:
                continue

            # For less granular rules, exclude backups that fall within more granular windows
            # This ensures we don't double-keep backups (e.g., a daily backup won't also be kept as monthly)
            if granular_cutoff is not None and tr_started >= granular_cutoff:
                continue

            bucket_key = _get_bucket_key(tr.started_at, unit)
            if bucket_key not in buckets:
                buckets[bucket_key] = []
            buckets[bucket_key].append(tr)

        # For each bucket, keep the N latest
        for bucket_key, bucket_trs in buckets.items():
            # Sort by started_at descending (latest first)
            bucket_trs.sort(
                key=lambda x: (
                    _ensure_tz_aware(x.started_at)
                    if x.started_at
                    else datetime.min.replace(tzinfo=timezone.utc)
                ),
                reverse=True,
            )
            for tr in bucket_trs[:keep_per_bucket]:
                keep_ids.add(tr.id)
                processed_candidates.add(tr.id)

    return keep_ids


class StalePreview(ValueError):
    """The reviewed scope, evidence or policy no longer matches."""


# One scheduler process owns both preview receipts and the target locks.
_receipts: dict[str, tuple[float, str]] = {}
_receipt_lock = threading.Lock()


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def repository_root() -> Path:
    if not os.environ.get("HB_REPOSITORY_ID"):
        raise OSError("Missing repository identity")
    from app.services.storage import repository_root as verified_root

    return verified_root()


def _receipt(revision: str, supplied: str | None, preview: bool) -> str:
    with _receipt_lock:
        now = time.monotonic()
        if preview:
            token = secrets.token_urlsafe(32)
            if len(_receipts) >= 256:
                _receipts.pop(next(iter(_receipts)))
            _receipts[token] = (now + 300, revision)
            return token
        if supplied is not None:
            expires, previous = _receipts.pop(supplied, (0.0, ""))
            if now >= expires or revision != previous:
                raise StalePreview("Review a new preview before cleanup")
        return supplied or ""


@dataclass
class Decision:
    copy: TargetRunModel
    reason: str
    fingerprint: str = ""
    decision: str = "keep"
    pending: str | None = None

    def public(self) -> dict[str, Any]:
        return {
            "id": self.copy.id,
            "target_id": self.copy.target_id,
            "bytes": self.copy.artifact_bytes or 0,
            "decision": self.decision,
            "reason": self.reason,
        }


def _plan_target(
    db: Session,
    target: Target,
    job_id: int | None,
    now: datetime,
    root: Path | None,
    unavailable: str | None,
    verified: dict[int, str] | None = None,
) -> tuple[list[Decision], str]:
    rows = (
        db.query(TargetRunModel)
        .filter_by(target_id=target.id, operation="backup", expired_at=None)
        .order_by(TargetRunModel.started_at.desc(), TargetRunModel.id.desc())
        .all()
    )
    copies = [c for c in rows if c.status == "success" or c.artifact_path]
    jobs = (
        db.query(JobModel)
        .join(TargetTag, TargetTag.tag_id == JobModel.tag_id)
        .filter(
            TargetTag.target_id == target.id,
            JobModel.enabled.is_(True),
            JobModel.archived_at.is_(None),
        )
        .order_by(JobModel.id)
        .all()
    )
    policies = {job.id: _get_effective_policy(db, job.id) for job in jobs}
    revision = _digest([(j.id, j.schedule_cron, policies[j.id]) for j in jobs])

    def hold(reason: str) -> tuple[list[Decision], str]:
        return [Decision(c, reason) for c in copies], revision

    if unavailable or root is None:
        return hold(unavailable or "Repository unavailable")
    if any(c.deletion_intent for c in copies):
        pending = []
        for c in copies:
            if c.deletion_intent and (job_id is None or c.run.job_id == job_id):
                pending.append(
                    Decision(c, "Incomplete expiry needs reconciliation", pending=c.deletion_intent)
                )
            else:
                pending.append(Decision(c, "Awaiting reconciliation of another copy"))
        return pending, revision
    if target.archived_at or not jobs or (job_id is not None and job_id not in policies):
        return hold("No active owner")
    if any(not policy or not policy.get("rules") for policy in policies.values()):
        return hold("No valid retention policy")
    for job in jobs:
        last = next((row for row in rows if row.run.job_id == job.id), None)
        if (
            last is None
            or last.status != "success"
            or not last.finished_at
            or last.run.status in {"failed", "partial", "skipped"}
        ):
            return hold("Latest capture did not succeed")
        start = _ensure_tz_aware(last.started_at)
        due = CronTrigger.from_crontab(job.schedule_cron, timezone=SERVER_TZ).get_next_fire_time(
            None, start + timedelta(microseconds=1)
        )
        if not due or due <= now or start > now:
            return hold("Capture overdue or timestamp uncertain")

    try:
        source = bound_source(target.plugin_name, target.plugin_config_json)
        for c in copies:
            identity = json.loads(c.source_identity_json or "{}")
            if (
                not isinstance(identity, dict)
                or identity.get("profile_id") != source.profile_id
                or c.run.job_id not in policies
                or not c.generation_id
                or not c.finished_at
                or c.source_identity_json != copies[0].source_identity_json
            ):
                return hold("Source or generation ownership is ambiguous")
        if verified is None:
            evidence = {c.id: inspect_copy(root, c, target) for c in copies}
        else:
            # Re-check identity for every survivor. expire() re-hashes the
            # candidate before journaling. A new, unverified row stops the pass.
            for c in copies:
                recheck_copy(root, c, target, verified.get(c.id, ""))
            evidence = verified
    except (ValueError, OSError, TypeError):
        return hold("Check source, file, digest and sidecar")
    if len({c.run_id for c in copies}) != len(copies):
        return hold("Multiple successful attempts share a run")
    if len({c.artifact_path for c in copies}) != len(copies):
        return hold("Duplicate artifact reference")
    floor = list(dict.fromkeys(c.generation_id for c in copies))[:2]
    proven = max(
        (_ensure_tz_aware(c.proven_at) for c in copies if c.proven_at is not None),
        default=None,
    )
    keeps = set()
    for policy in policies.values():
        if policy:
            keeps.update(compute_keep_set(copies, policy, now))

    decisions = []
    for c in copies:
        if c.held:
            reason = "Explicit hold"
        elif c.proven_at is not None and _ensure_tz_aware(c.proven_at) == proven:
            reason = "Latest restore proof"
        elif c.generation_id in floor:
            reason = "Two newest generations"
        elif c.id in keeps:
            reason = "Kept by a schedule"
        elif job_id is not None and c.run.job_id != job_id:
            reason = "Outside requested job"
        else:
            decisions.append(
                Decision(c, "Outside every retention window", evidence[c.id], "delete")
            )
            continue
        decisions.append(Decision(c, reason, evidence[c.id]))
    return decisions, revision


class RetentionService:
    def __init__(self, db: Session, clock: Callable[[], datetime] | None = None) -> None:
        self.db = db
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def get_effective_policy(self, job_id: int) -> Optional[Dict[str, Any]]:
        return _get_effective_policy(self.db, job_id)

    def preview(self, job_id: int, target_id: int) -> dict[str, Any]:
        return self.apply_for_job_target(job_id, target_id, dry_run=True)

    def apply_all(self, dry_run: bool = False, *, preview_id: str | None = None) -> dict[str, Any]:
        return self._run(None, None, dry_run, preview_id)

    def apply_for_job_target(
        self,
        job_id: int,
        target_id: int,
        dry_run: bool = False,
        *,
        preview_id: str | None = None,
        lock_held: bool = False,
    ) -> dict[str, Any]:
        return self._run(job_id, target_id, dry_run, preview_id, lock_held)

    def _run(
        self,
        job_id: int | None,
        target_id: int | None,
        preview: bool,
        receipt: str | None,
        lock_held: bool = False,
    ) -> dict[str, Any]:
        db = self.db
        now = self.clock()
        root = None
        free = None
        suspended = None
        try:
            root = repository_root()
            free = shutil.disk_usage(root).free
        except OSError:
            suspended = "Cleanup suspended. Check storage mount and repository identity."
            root = None
        query = db.query(Target).order_by(Target.id)
        if target_id is not None:
            query = query.filter(Target.id == target_id)
        targets = query.all()
        decisions = []
        policies = {}
        with ExitStack() as stack:
            for t in targets:
                lock = get_target_operation_lock(t.id)
                blocked = suspended
                if not lock_held:
                    if lock.acquire(blocking=False):
                        stack.callback(lock.release)
                    else:
                        blocked = "Capture or reader active"
                db.refresh(t)
                group, policies[t.id] = _plan_target(db, t, job_id, now, root, blocked)
                decisions.extend(group)
            revision = _digest(policies)
            snapshot = _digest(
                (
                    job_id,
                    target_id,
                    revision,
                    suspended,
                    [(d.public(), d.fingerprint, d.pending) for d in decisions],
                )
            )
            token = _receipt(snapshot, receipt, preview)
            if not preview and root:
                self._execute(root, decisions, job_id, policies)
        return {
            "observed_at": now.isoformat(),
            "policy_revision": revision,
            "preview_id": token,
            "suspension_reason": suspended,
            "free_bytes": free,
            "targets_processed": len(targets),
            "items": [d.public() for d in decisions],
            "held_bytes": sum(
                d.copy.artifact_bytes or 0 for d in decisions if d.decision == "keep"
            ),
            "reconcile_count": sum(bool(d.pending) for d in decisions),
            "keep_count": sum(d.decision == "keep" for d in decisions),
            "delete_count": sum(d.decision in {"delete", "deleted"} for d in decisions),
            "failed_count": sum(d.decision == "failed" for d in decisions),
        }

    def _execute(
        self, root: Path, decisions: list[Decision], job_id: int | None, policies: dict[int, str]
    ) -> None:
        db = self.db
        verified = {d.copy.id: d.fingerprint for d in decisions if d.fingerprint}
        failed = set()
        for d in decisions:
            tid = d.copy.target_id
            if tid in failed:
                d.decision, d.reason = "keep", "Earlier expiry failed"
                continue
            if not d.pending and d.decision != "delete":
                continue
            try:
                if repository_root() != root:
                    raise ValueError("Mount changed")
                db.expire_all()
                target = d.copy.target
                if d.pending != d.copy.deletion_intent:
                    raise ValueError("Expiry intent changed")
                if d.pending:
                    reconcile(db, root, d.copy, target)
                    if d.copy.expired_at:
                        d.decision, d.reason = "deleted", "Recovered interrupted expiry"
                    else:
                        d.reason = "Intact copy retained after interrupted expiry"
                    continue
                fresh, revision = _plan_target(
                    db, target, job_id, self.clock(), root, None, verified
                )
                if revision != policies[tid] or not any(
                    x.copy.id == d.copy.id
                    and x.decision == "delete"
                    and x.fingerprint == d.fingerprint
                    for x in fresh
                ):
                    raise ValueError("Evidence changed")
                expire(db, root, d.copy, target, d.fingerprint)
                d.decision = "deleted"
            except (ValueError, OSError, SQLAlchemyError):
                db.rollback()
                d.decision, d.reason = (
                    "failed",
                    "Check repository and pending expiry before retrying",
                )
                failed.add(tid)


def apply_retention(
    db: Session, job_id: int, target_id: int, dry_run: bool = False, *, lock_held: bool = False
) -> dict[str, Any]:
    return RetentionService(db).apply_for_job_target(
        job_id, target_id, dry_run, lock_held=lock_held
    )


def apply_retention_all(db: Session, dry_run: bool = False) -> dict[str, Any]:
    return RetentionService(db).apply_all(dry_run)
