"""Prometheus metrics derived from target protection, cached storage observation, and maintenance."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, FastAPI
from fastapi.responses import PlainTextResponse
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.access import AccessMiddleware
from app.core.db import get_session
from app.models import MaintenanceJob, MaintenanceRun, Target, TargetRun
from app.schemas.protection import TargetProtectionSummary
from app.services.protection import ProtectionSummaryService
from app.services.storage import (
    effective_observation_status,
    load_observation,
    observation_state_path,
)

router = APIRouter(tags=["metrics"])


def _sanitize_label_value(value: str) -> str:
    """Escape a value for Prometheus text-format labels."""
    return value.replace("\\", r"\\").replace('"', r"\"").replace("\n", r"\n")[:200]


def _labels(summary: TargetProtectionSummary) -> str:
    return (
        f'target_id="{summary.target_id}",'
        f'target_name="{_sanitize_label_value(summary.target_name)}",'
        f'target_slug="{_sanitize_label_value(summary.target_slug)}"'
    )


def _extract_failed_count(result_json: str | None) -> int | None:
    if not result_json:
        return None
    try:
        parsed = json.loads(result_json)
    except (ValueError, TypeError):
        return None
    if not isinstance(parsed, dict):
        return None
    raw = parsed.get("failed_count")
    if type(raw) is int and raw >= 0:
        return raw
    return None


def pilot_report() -> FastAPI:
    """Scrape the disposable worker catalog without initializing the web scheduler."""
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.add_middleware(AccessMiddleware)
    catalog = observation_state_path().with_name("catalog.db")
    engine = create_engine(f"sqlite:///file:{catalog}?mode=ro&uri=true")

    @app.get("/metrics", response_class=PlainTextResponse)
    def report() -> str:
        with Session(engine) as db:
            return "\n".join(_pilot_metrics(db)) + "\n"

    return app


def _pilot_metrics(db: Session) -> list[str]:
    heartbeat = observation_state_path().with_name("scheduler.heartbeat")
    try:
        last_seen = heartbeat.stat().st_mtime
    except OSError:
        last_seen = 0.0
    row = (
        db.query(TargetRun)
        .join(Target)
        .filter(
            Target.plugin_name == "invoiceninja_composite",
            Target.archived_at.is_(None),
            TargetRun.status == "success",
            TargetRun.expired_at.is_(None),
        )
        .order_by(TargetRun.id.desc())
        .first()
    )
    cut = 0.0
    if row and row.source_identity_json:
        try:
            cut = datetime.fromisoformat(json.loads(row.source_identity_json)["cut"]).timestamp()
        except (TypeError, KeyError, ValueError, OSError, OverflowError):
            pass
    return [
        "# TYPE homelab_backup_scheduler_heartbeat_timestamp_seconds gauge",
        f"homelab_backup_scheduler_heartbeat_timestamp_seconds {last_seen:.6f}",
        "# TYPE homelab_backup_billing_verified_cut_timestamp_seconds gauge",
        f"homelab_backup_billing_verified_cut_timestamp_seconds {cut:.6f}",
    ]


@router.get("/metrics", response_class=PlainTextResponse)
def metrics(db: Session = Depends(get_session)) -> str:
    """Serve protection, cached storage observation, expected-target, and maintenance metrics."""
    now = datetime.now(timezone.utc)
    obs = load_observation()
    obs_status, is_fresh = effective_observation_status(obs, now=now)
    evidence_usable = bool(
        obs is not None
        and is_fresh
        and obs.repository_identity_ok
        and obs.scan_complete
        and obs_status in {"ok", "read_only", "full"}
    )

    protection_service = ProtectionSummaryService(db)
    summaries = protection_service.list_targets(now=now, observation=obs)
    expected_report = protection_service.evaluate_expected_targets(summaries)
    stale_running_runs = protection_service.count_stale_running_runs(now=now)

    lines = [
        "# HELP homelab_backup_target_covering_jobs Enabled jobs currently covering the target",
        "# TYPE homelab_backup_target_covering_jobs gauge",
        "# HELP homelab_backup_target_latest_attempt_info Latest backup attempt outcome",
        "# TYPE homelab_backup_target_latest_attempt_info gauge",
        "# HELP homelab_backup_target_last_attempt_timestamp_seconds Unix timestamp of the latest backup attempt",
        "# TYPE homelab_backup_target_last_attempt_timestamp_seconds gauge",
        "# HELP homelab_backup_target_last_success_timestamp_seconds Unix timestamp of the latest verified backup",
        "# TYPE homelab_backup_target_last_success_timestamp_seconds gauge",
        "# HELP homelab_backup_target_artifact_age_seconds Age of the latest verified backup artifact",
        "# TYPE homelab_backup_target_artifact_age_seconds gauge",
        "# HELP homelab_backup_target_next_run_timestamp_seconds Unix timestamp of the next scheduled backup",
        "# TYPE homelab_backup_target_next_run_timestamp_seconds gauge",
        "# HELP homelab_backup_target_consecutive_failures Consecutive completed backup runs that failed for the target",
        "# TYPE homelab_backup_target_consecutive_failures gauge",
        "# HELP homelab_backup_target_gap_info Current protection gap reason",
        "# TYPE homelab_backup_target_gap_info gauge",
    ]

    for summary in summaries:
        labels = _labels(summary)
        lines.append(
            f"homelab_backup_target_covering_jobs{{{labels}}} {len(summary.covering_jobs)}"
        )
        lines.append(
            "homelab_backup_target_consecutive_failures"
            f"{{{labels}}} {summary.consecutive_failures}"
        )
        if summary.latest_attempt is not None:
            status_val = _sanitize_label_value(summary.latest_attempt.status)
            lines.append(
                f'homelab_backup_target_latest_attempt_info{{{labels},status="{status_val}"}} 1'
            )
            lines.append(
                "homelab_backup_target_last_attempt_timestamp_seconds"
                f"{{{labels}}} {summary.latest_attempt.started_at.timestamp():.6f}"
            )
        if summary.latest_success is not None:
            lines.append(
                "homelab_backup_target_last_success_timestamp_seconds"
                f"{{{labels}}} {summary.latest_success.finished_at.timestamp():.6f}"
            )
            lines.append(
                "homelab_backup_target_artifact_age_seconds"
                f"{{{labels}}} {summary.latest_success.age_seconds:.6f}"
            )
        if summary.next_run_at is not None:
            lines.append(
                "homelab_backup_target_next_run_timestamp_seconds"
                f"{{{labels}}} {summary.next_run_at.timestamp():.6f}"
            )
        if summary.gap_reason is not None:
            reason = _sanitize_label_value(summary.gap_reason.value)
            lines.append(f'homelab_backup_target_gap_info{{{labels},reason="{reason}"}} 1')

    # Observer heartbeat, scan freshness, and repository state (cached locally only)
    lines.extend(
        [
            "# HELP homelab_backup_observer_heartbeat_timestamp_seconds Unix timestamp of the last storage observer heartbeat",
            "# TYPE homelab_backup_observer_heartbeat_timestamp_seconds gauge",
            "# HELP homelab_backup_observer_last_scan_timestamp_seconds Unix timestamp of the last completed storage observation",
            "# TYPE homelab_backup_observer_last_scan_timestamp_seconds gauge",
            "# HELP homelab_backup_observer_scan_age_seconds Age of the cached storage observation in seconds",
            "# TYPE homelab_backup_observer_scan_age_seconds gauge",
            "# HELP homelab_backup_observer_scan_fresh Whether the cached storage observation is within freshness limits",
            "# TYPE homelab_backup_observer_scan_fresh gauge",
            "# HELP homelab_backup_observer_scan_complete Whether the cached storage observation completed without scan errors",
            "# TYPE homelab_backup_observer_scan_complete gauge",
            "# HELP homelab_backup_repository_identity_ok Whether repository identity matches HB_REPOSITORY_ID",
            "# TYPE homelab_backup_repository_identity_ok gauge",
            "# HELP homelab_backup_repository_writable Whether repository is writable and has free space",
            "# TYPE homelab_backup_repository_writable gauge",
            "# HELP homelab_backup_repository_empty Whether the verified repository currently contains no backup directories",
            "# TYPE homelab_backup_repository_empty gauge",
            "# HELP homelab_backup_repository_status_info Current observed repository state",
            "# TYPE homelab_backup_repository_status_info gauge",
            "# HELP homelab_backup_repository_free_bytes Available bytes in the observed repository",
            "# TYPE homelab_backup_repository_free_bytes gauge",
            "# HELP homelab_backup_repository_total_bytes Total bytes in the observed repository",
            "# TYPE homelab_backup_repository_total_bytes gauge",
            "# HELP homelab_backup_repository_verified_points Count of readable backup points verified by the observer",
            "# TYPE homelab_backup_repository_verified_points gauge",
        ]
    )

    if obs is not None:
        lines.append(
            f"homelab_backup_observer_heartbeat_timestamp_seconds {obs.heartbeat_at.timestamp():.6f}"
        )
        lines.append(
            f"homelab_backup_observer_last_scan_timestamp_seconds {obs.observed_at.timestamp():.6f}"
        )
        scan_age = max((now - obs.observed_at).total_seconds(), 0.0)
        lines.append(f"homelab_backup_observer_scan_age_seconds {scan_age:.6f}")

    lines.append(f"homelab_backup_observer_scan_fresh {1 if is_fresh else 0}")
    lines.append(
        f"homelab_backup_observer_scan_complete {1 if (obs is not None and is_fresh and obs.scan_complete) else 0}"
    )
    lines.append(
        f"homelab_backup_repository_identity_ok {1 if (obs is not None and is_fresh and obs.repository_identity_ok) else 0}"
    )
    lines.append(
        f"homelab_backup_repository_writable {1 if (obs is not None and is_fresh and obs.writable) else 0}"
    )
    lines.append(
        f"homelab_backup_repository_empty {1 if (obs is not None and is_fresh and obs.empty) else 0}"
    )
    lines.append(
        f'homelab_backup_repository_status_info{{status="{_sanitize_label_value(obs_status)}"}} 1'
    )
    if obs is not None and is_fresh and obs.free_bytes is not None:
        lines.append(f"homelab_backup_repository_free_bytes {obs.free_bytes}")
    if obs is not None and is_fresh and obs.total_bytes is not None:
        lines.append(f"homelab_backup_repository_total_bytes {obs.total_bytes}")
    verified_count = len(obs.verified_target_run_ids) if evidence_usable and obs is not None else 0
    lines.append(f"homelab_backup_repository_verified_points {verified_count}")

    # Stale running backup runs
    lines.extend(
        [
            "# HELP homelab_backup_stale_running_runs Active backup runs older than the stale threshold",
            "# TYPE homelab_backup_stale_running_runs gauge",
            f"homelab_backup_stale_running_runs {stale_running_runs}",
        ]
    )

    # Explicit expected targets independent of DB discovery
    lines.extend(
        [
            "# HELP homelab_backup_expected_targets_configured Whether HB_EXPECTED_TARGETS_FILE is configured",
            "# TYPE homelab_backup_expected_targets_configured gauge",
            f"homelab_backup_expected_targets_configured {1 if expected_report.configured else 0}",
            "# HELP homelab_backup_expected_targets_valid Whether HB_EXPECTED_TARGETS_FILE is valid (or unset)",
            "# TYPE homelab_backup_expected_targets_valid gauge",
            f"homelab_backup_expected_targets_valid {1 if expected_report.valid else 0}",
            "# HELP homelab_backup_expected_target_present Whether an expected target slug exists and is active",
            "# TYPE homelab_backup_expected_target_present gauge",
            "# HELP homelab_backup_expected_target_protected Whether an expected target has verified, non-overdue protection",
            "# TYPE homelab_backup_expected_target_protected gauge",
            "# HELP homelab_backup_expected_target_stale Whether an expected target is missing, unverified, or overdue",
            "# TYPE homelab_backup_expected_target_stale gauge",
        ]
    )
    for expected_item in expected_report.items:
        slug_label = f'target_slug="{_sanitize_label_value(expected_item.slug)}"'
        lines.append(
            f"homelab_backup_expected_target_present{{{slug_label}}} {1 if expected_item.present else 0}"
        )
        lines.append(
            f"homelab_backup_expected_target_protected{{{slug_label}}} {1 if expected_item.protected else 0}"
        )
        lines.append(
            f"homelab_backup_expected_target_stale{{{slug_label}}} {1 if expected_item.stale else 0}"
        )

    # Maintenance item failures from persisted MaintenanceRun.result_json.failed_count
    lines.extend(
        [
            "# HELP homelab_backup_maintenance_last_run_failed_items Persisted failed_count from the latest maintenance run",
            "# TYPE homelab_backup_maintenance_last_run_failed_items gauge",
        ]
    )
    maintenance_jobs = db.query(MaintenanceJob).order_by(MaintenanceJob.key.asc()).all()
    for mjob in maintenance_jobs:
        latest_run = (
            db.query(MaintenanceRun)
            .filter(MaintenanceRun.maintenance_job_id == mjob.id)
            .order_by(MaintenanceRun.started_at.desc(), MaintenanceRun.id.desc())
            .first()
        )
        if latest_run is None:
            continue
        failed_count = _extract_failed_count(latest_run.result_json)
        if failed_count is None:
            continue
        job_labels = (
            f'job_key="{_sanitize_label_value(mjob.key)}",'
            f'job_type="{_sanitize_label_value(mjob.job_type)}"'
        )
        lines.append(
            f"homelab_backup_maintenance_last_run_failed_items{{{job_labels}}} {failed_count}"
        )

    lines.extend(_pilot_metrics(db))
    return "\n".join(lines) + "\n"
