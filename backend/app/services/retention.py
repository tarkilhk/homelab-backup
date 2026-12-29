"""Calendar retention rules. Cleanup is suspended until expiry is safe."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.models import Job as JobModel
from app.models import Settings as SettingsModel
from app.models.runs import TargetRun as TargetRunModel
from app.schemas.settings import RetentionPolicy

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
        if policy:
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


def _suspended() -> Dict[str, Any]:
    """Never scan, mutate or claim successful removal while expiry is disabled."""
    return {
        "suspension_reason": "Automatic and manual cleanup are suspended for safety. Storage use will grow.",
        "keep_count": 0,
        "delete_count": 0,
        "deleted_paths": [],
        "failed_count": 0,
        "failed_paths": [],
    }


def apply_retention(
    db: Session, job_id: int, target_id: int, dry_run: bool = False
) -> Dict[str, Any]:
    return _suspended()


def apply_retention_all(db: Session, dry_run: bool = False) -> Dict[str, Any]:
    return {"targets_processed": 0, **_suspended()}


class RetentionService:
    """Service class for retention operations."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def get_effective_policy(self, job_id: int) -> Optional[Dict[str, Any]]:
        """Get the effective retention policy for a job."""
        return _get_effective_policy(self.db, job_id)

    def apply_for_job_target(
        self,
        job_id: int,
        target_id: int,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Apply retention for a specific job/target pair."""
        return apply_retention(self.db, job_id, target_id, dry_run=dry_run)

    def apply_all(self, dry_run: bool = False) -> Dict[str, Any]:
        """Apply retention to all job/target pairs (nightly cleanup)."""
        return apply_retention_all(self.db, dry_run=dry_run)

    def preview(self, job_id: int, target_id: int) -> Dict[str, Any]:
        """Preview what retention would delete (dry run)."""
        return apply_retention(self.db, job_id, target_id, dry_run=True)
