# Backup protection facts

The Dashboard and private monitoring endpoint share a protection summary for
each active target. An independent list of expected target slugs lets the
monitor notice a missing target even if the scheduler has forgotten it.

## What counts as a validated backup

A successful row must have a completion time, path, positive size and digest.
It also needs a fresh, complete repository observation matching the configured
store and the recorded file and sidecar. Expired copies and pending deletion
intents cannot count. Full and read-only stores can still have readable points.
Report write capability separately. Reading a copy does not prove that an
application can restore it or that a second store exists.

Retries remain visible as individual target attempts. Latest outcome and
consecutive-failure calculations use the final attempt for each parent run, so a
failed first attempt followed by a successful retry is one successful run rather
than one current failure.

## Gap reasons

| Gap | Meaning |
| --- | --- |
| `not_scheduled` | No active schedule covers the target |
| `evidence_unavailable` | Observation missing, failed, incomplete or stale |
| `never_succeeded` | No currently verified successful point |
| `scheduled_backup_missing` | A covered schedule was due after the last verified success |

An active covering run suppresses a missed schedule only for a bounded
interval. `HB_STALE_RUN_SECONDS` defaults to six hours. Check the failed
attempts as well as the latest readable artifact.

## Observer and alerting

The backend runs one bounded subprocess per observation. The delay between
scans defaults to 60 seconds, the timeout to 30 seconds, and evidence expires
after 300 seconds. Set `HB_OBSERVER_INTERVAL_SECONDS`,
`HB_OBSERVER_TIMEOUT_SECONDS` and `HB_OBSERVATION_MAX_AGE_SECONDS` to fit
measured full digest verification time and monitoring cadence. Large stores
may exceed the budget. A timeout means unknown protection. Treat missing
data as an incident until a complete scan finishes. API readiness depends on
SQLite. A storage failure must leave the console available for diagnosis.

Supply `HB_EXPECTED_TARGETS_FILE` on the controller as a read-only JSON
array of expected slugs, independently maintained from target discovery.
Configure a separate monitor to alert on the following conditions.

- Scrape unavailable, heartbeat absent, heartbeat older than the evidence
  budget, or `homelab_backup_observer_scan_fresh` or
  `homelab_backup_observer_scan_complete` equal to zero.
- `homelab_backup_repository_identity_ok` or
  `homelab_backup_repository_writable` equal to zero. Investigate the mount,
  ID and free space before enabling writes. Alert on low
  `homelab_backup_repository_free_bytes` ahead of the configured write floor.
- Missing or invalid expectations, `homelab_backup_expected_target_stale`
  equal to one, positive `homelab_backup_stale_running_runs` or positive
  `homelab_backup_maintenance_last_run_failed_items`.

The repository ships the metrics. No external notification route is assumed.

## Durable dispatch outcomes

Manual and scheduled jobs that resolve no targets finish as failed runs.
Scheduled overlap prevention creates a terminal `skipped` run instead of only a
log line. Per-target retries create one TargetRun row per attempt. This keeps the
Runs UI and database ledger truthful without adding a second event subsystem.
When the backend starts, attempts left `running` by the previous process are
finished as failed with `Interrupted by application restart`; they cannot remain
active indefinitely or suppress a real `scheduled_backup_missing` gap.

## Prometheus metrics

`GET /metrics` exports these target-level metrics with `target_id`, `target_name`,
and `target_slug` labels:

- `homelab_backup_target_covering_jobs`
- `homelab_backup_target_latest_attempt_info{status=...}`
- `homelab_backup_target_last_attempt_timestamp_seconds`
- `homelab_backup_target_last_success_timestamp_seconds`
- `homelab_backup_target_artifact_age_seconds`
- `homelab_backup_target_next_run_timestamp_seconds`
- `homelab_backup_target_consecutive_failures`
- `homelab_backup_target_gap_info{reason=...}`

Timestamp and age series are omitted when the corresponding fact does not exist.
Gap series are emitted only for targets with a current gap. Example alert inputs:

```promql
homelab_backup_target_gap_info == 1
```

```promql
homelab_backup_target_consecutive_failures > 0
```

The former exposes the exact reason as a label, allowing Alertmanager rules to
route or describe `not_scheduled`, `never_succeeded`, and
`scheduled_backup_missing` differently.
