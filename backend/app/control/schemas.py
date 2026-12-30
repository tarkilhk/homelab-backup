"""Strict request and response contracts for the service-first console and worker sync."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DISPLAY_TIMEZONE = "Asia/Singapore"
_TZ = ZoneInfo(DISPLAY_TIMEZONE)
_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$")
_PLUGIN_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,39}$")
_DISPLAY_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()+-]{0,119}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

ServiceTier = Literal["work", "other"]
WorkerStatus = Literal["online", "offline", "never_reported", "catalog_mismatch"]
AttemptKind = Literal["backup", "probe"]
AttemptTrigger = Literal["scheduled", "manual"]
AttemptStatus = Literal["queued", "running", "verified", "failed", "expired"]
ServiceStatusCode = Literal[
    "healthy",
    "overdue",
    "failed",
    "running",
    "disabled",
    "archived",
    "unscheduled",
    "worker_offline",
    "worker_never_reported",
    "catalog_mismatch",
    "profile_missing",
    "no_verified_backup",
]


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def format_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def validate_cron(expr: str) -> str:
    cleaned = " ".join(expr.strip().split())
    if len(cleaned.split()) != 5:
        raise ValueError("Schedule must be a 5-field cron expression")
    try:
        CronTrigger.from_crontab(cleaned, timezone=_TZ)
    except ValueError as exc:
        raise ValueError("Invalid cron expression") from exc
    return cleaned


def next_runs_utc(expr: str | None, *, enabled: bool, now: datetime, count: int = 3) -> list[str]:
    if not expr or not enabled:
        return []
    trigger = CronTrigger.from_crontab(expr, timezone=_TZ)
    cursor = now.astimezone(_TZ)
    runs: list[str] = []
    for _ in range(count):
        nxt = trigger.get_next_fire_time(None, cursor + timedelta(seconds=1))
        if nxt is None:
            break
        runs.append(format_utc(nxt) or "")
        cursor = nxt
    return [r for r in runs if r]


def previous_run_utc(expr: str | None, *, now: datetime) -> datetime | None:
    """Return the most recent cron firing time strictly before `now` within the last 31 days."""
    if not expr:
        return None
    trigger = CronTrigger.from_crontab(expr, timezone=_TZ)
    now_local = now.astimezone(_TZ)
    # Search backwards over progressively larger windows to keep cost tiny.
    for lookback_hours in (2, 26, 24 * 8, 24 * 32):
        cursor = now_local - timedelta(hours=lookback_hours)
        last: datetime | None = None
        for _ in range(2000):
            nxt = trigger.get_next_fire_time(
                last, cursor if last is None else last + timedelta(seconds=1)
            )
            if nxt is None or nxt >= now_local:
                break
            last = nxt
        if last is not None:
            return last.astimezone(timezone.utc)
    return None


def _clean_labels(values: list[str]) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in values:
        item = " ".join(raw.strip().split())
        if not item:
            continue
        if not _LABEL_RE.fullmatch(item):
            raise ValueError("Invalid label")
        key = item.lower()
        if key not in seen:
            seen.add(key)
            cleaned.append(item)
    if len(cleaned) > 12:
        raise ValueError("At most 12 labels are allowed")
    return cleaned


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class ReportedProfile(StrictModel):
    profile_id: str = Field(pattern=_ID_RE.pattern)
    service_id: UUID
    source_id: UUID
    plugin_name: str = Field(pattern=_PLUGIN_RE.pattern)
    display_name: str = Field(pattern=_DISPLAY_NAME_RE.pattern)
    tier: ServiceTier = "work"
    scope_summary: str = Field(min_length=1, max_length=300)
    exclusions_summary: str = Field(default="", max_length=300)
    recovery_note: str = Field(default="", max_length=300)


class AttemptReport(StrictModel):
    attempt_id: UUID
    service_id: UUID
    kind: AttemptKind
    trigger: AttemptTrigger
    status: Literal["running", "verified", "failed"]
    started_at: datetime
    cut_time: datetime | None = None
    finished_at: datetime | None = None
    verified_at: datetime | None = None
    source_version: str | None = Field(default=None, max_length=200)
    repository_id: str | None = Field(default=None, pattern=_HEX64_RE.pattern)
    snapshot_id: str | None = Field(default=None, pattern=_HEX64_RE.pattern)
    manifest_digest: str | None = Field(default=None, pattern=_HEX64_RE.pattern)
    capture_id: UUID | None = None
    bytes_total: int | None = Field(default=None, ge=0)
    error_code: str | None = Field(default=None, max_length=64)
    message: str | None = Field(default=None, max_length=300)

    @field_validator("started_at", "cut_time", "finished_at", "verified_at")
    @classmethod
    def require_tz(cls, v: datetime | None) -> datetime | None:
        if v is not None and v.tzinfo is None:
            raise ValueError("Timestamp must include timezone")
        return v

    @model_validator(mode="after")
    def require_verified_backup_evidence(self) -> AttemptReport:
        if self.kind == "backup" and self.status == "verified":
            if (
                self.cut_time is None
                or self.verified_at is None
                or self.repository_id is None
                or self.snapshot_id is None
                or self.manifest_digest is None
                or self.bytes_total is None
            ):
                raise ValueError("Verified backup report requires complete snapshot evidence")
        return self


class WorkerSyncRequest(StrictModel):
    catalog_id: UUID | None = None
    applied_revision: int = Field(default=0, ge=0)
    applied_service_ids: list[UUID] = Field(default_factory=list, max_length=200)
    heartbeat_at: datetime
    profiles: list[ReportedProfile] = Field(default_factory=list, max_length=200)
    results: list[AttemptReport] = Field(default_factory=list, max_length=200)

    @field_validator("heartbeat_at")
    @classmethod
    def require_heartbeat_tz(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("Heartbeat must include timezone")
        return v


class WorkerScheduleDirective(BaseModel):
    service_id: UUID
    profile_id: str
    schedule_cron: str | None
    enabled: bool
    revision: int


class WorkerPendingRequest(BaseModel):
    attempt_id: UUID
    service_id: UUID
    profile_id: str
    kind: AttemptKind
    requested_at: str
    expires_at: str


class WorkerSyncResponse(BaseModel):
    catalog_id: str
    catalog_status: Literal["ok", "mismatch"]
    revision: int
    server_time: str
    schedules: list[WorkerScheduleDirective]
    requests: list[WorkerPendingRequest]
    acked_attempt_ids: list[str]


class ServiceCreateRequest(StrictModel):
    worker_id: str = Field(pattern=_ID_RE.pattern)
    profile_id: str = Field(pattern=_ID_RE.pattern)
    name: str | None = Field(default=None, pattern=_DISPLAY_NAME_RE.pattern)
    tier: ServiceTier | None = None
    schedule_cron: str
    enabled: bool = True
    labels: list[str] = Field(default_factory=list)
    retention_policy_url: str | None = Field(default=None, max_length=300)
    monitoring_url: str | None = Field(default=None, max_length=300)

    @field_validator("schedule_cron")
    @classmethod
    def check_cron(cls, v: str) -> str:
        return validate_cron(v)

    @field_validator("labels")
    @classmethod
    def check_labels(cls, v: list[str]) -> list[str]:
        return _clean_labels(v)


class ServiceUpdateRequest(StrictModel):
    name: str | None = Field(default=None, pattern=_DISPLAY_NAME_RE.pattern)
    tier: ServiceTier | None = None
    schedule_cron: str | None = None
    enabled: bool | None = None
    labels: list[str] | None = None

    @field_validator("schedule_cron")
    @classmethod
    def check_cron(cls, v: str | None) -> str | None:
        return None if v is None else validate_cron(v)

    @field_validator("labels")
    @classmethod
    def check_labels(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else _clean_labels(v)


class AttemptView(BaseModel):
    attempt_id: str
    service_id: str
    worker_id: str
    kind: AttemptKind
    trigger: AttemptTrigger
    status: AttemptStatus
    requested_at: str
    expires_at: str | None
    started_at: str | None
    cut_time: str | None
    finished_at: str | None
    verified_at: str | None
    source_version: str | None
    repository_id: str | None
    snapshot_id: str | None
    manifest_digest: str | None
    capture_id: str | None
    bytes_total: int | None
    restore_tested_at: str | None
    restore_drill_id: str | None
    error_code: str | None
    message: str | None


class UnscheduledProfileView(BaseModel):
    worker_id: str
    worker_name: str
    profile_id: str
    service_id: str
    plugin_name: str
    display_name: str
    tier: ServiceTier
    scope_summary: str
    exclusions_summary: str
    recovery_note: str


class WorkerView(BaseModel):
    worker_id: str
    display_name: str
    expected: bool
    status: WorkerStatus
    last_seen_at: str | None
    applied_revision: int
    catalog_mismatch: bool


class ServiceSummaryView(BaseModel):
    service_id: str
    source_id: str
    name: str
    tier: ServiceTier
    worker_id: str
    worker_name: str
    worker_status: WorkerStatus
    worker_last_seen_at: str | None
    profile_id: str
    plugin_name: str
    profile_missing: bool
    scope_summary: str
    exclusions_summary: str
    recovery_note: str
    schedule_cron: str | None
    enabled: bool
    sync_pending: bool
    next_runs: list[str]
    labels: list[str]
    status_code: ServiceStatusCode
    status_label: str
    status_detail: str
    overdue_minutes: int | None
    latest_attempt: AttemptView | None
    last_verified_attempt: AttemptView | None
    last_restore_tested_attempt: AttemptView | None
    latest_verified_is_restore_tested: bool
    retention_note: str
    retention_policy_url: str | None
    monitoring_url: str | None
    archived_at: str | None = None


class ActivityItemView(AttemptView):
    service_name: str
    worker_name: str
    service_archived: bool


class ActivityResponse(BaseModel):
    server_time: str
    display_timezone: str
    items: list[ActivityItemView]


class SettingsOverviewResponse(BaseModel):
    server_time: str
    display_timezone: str
    retention_note: str
    retention_policy_url: str | None
    monitoring_url: str | None
    email_notifications_configured: bool
    archived_services_count: int
    workers: list[WorkerView]


class ServicesOverviewResponse(BaseModel):
    server_time: str
    display_timezone: str
    services: list[ServiceSummaryView]
    unscheduled_profiles: list[UnscheduledProfileView]
    missing_workers: list[WorkerView]
    workers: list[WorkerView]


class ServiceDetailResponse(BaseModel):
    server_time: str
    display_timezone: str
    service: ServiceSummaryView
    recovery_points: list[AttemptView]
    attempts: list[AttemptView]


class RestoreReceipt(StrictModel):
    receipt_id: UUID
    service_id: UUID
    source_id: UUID
    repository_id: str = Field(pattern=_HEX64_RE.pattern)
    snapshot_id: str = Field(pattern=_HEX64_RE.pattern)
    manifest_digest: str = Field(pattern=_HEX64_RE.pattern)
    tested_at: datetime
    readback_ok: Literal[True]
    restart_ok: Literal[True]

    @field_validator("tested_at")
    @classmethod
    def require_tested_tz(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("tested_at must include timezone")
        return v
