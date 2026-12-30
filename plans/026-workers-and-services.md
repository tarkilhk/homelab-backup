# 026 · Local workers and a service-first console

**All three milestones complete (isolated).** [Plan 025](025-homelab-backup.md)
records isolated results. This implements Plan 026 on a separate branch
(`feat/026-workers-services`) against disposable state. It changes no running
job, permission, network route or data. Keep both installations and Proxmox.

**Default to the simplest option that meets the recovery need.** Homelab
Backup captures, verifies and alerts. `homelab-infra` supplies the policy
and schedule. Restic handles retention and pruning on the NAS.

**Product test.** Open Invoice Ninja, see what is protected, change the
schedule, start a backup, follow it and find the last tested copy on one
page. Stop the server and restart the worker. The next backup must still
run. Later, turn off the Docker VM and prove the NAS worker continues
independently. The DMZ has a separate access decision below.

## What changed

[Plan 024](024-v2/pilot-and-product.md#m33--user-journeys) proposed a direct
service schedule and filtered activity. In [025](025-homelab-backup.md#milestone-3--operator-console)
we protected existing controls by retaining the old screens. The dashboard
improved, but the old browser exercise (`frontend/e2e/console.pw.ts`, retired in Milestone 3) still
requires moving between Jobs, Runs, Groups and Tags. `Job.tag_id` (`backend/app/models/jobs.py`, retired)
is mandatory and dispatch (`backend/app/services/jobs.py`, retired) expands group and
target membership at execution time. Renaming those pages would preserve
the problem.

025 also centralised scheduling to avoid synchronising independent schedulers.
The SSH lab (`backend/app/primary/pull.py`, retired in Milestone 3) exercised fixed commands on
loopback. A Docker outage stopped all new pulls. We now choose **one owner
per service instance**, with its own local schedule. No backup SSH, remote
shells, shared SQLite, broker, dynamic placement, automatic failover or
replication. Remove the SSH execution path when the replacement passes the
equivalent failure and recovery cases. Keep the recorded results.

## Start with the service

**Services** is home. Show work and overdue services first, with scope,
host, last verified source time, last application test of that exact copy,
next run and one useful action. Keep an older tested point visible even
when a newer point exists. Flag reported profiles without a schedule
and expected hosts that have never reported.
An absent worker, missing proof, unknown current availability and a failed
attempt each need different explanations. Drop plugin totals and global
success percentages from the first screen.

**Example detail, illustrative data for the later DMZ case**

> **Cal.com · DMZ** — backup overdue by 12 minutes
>
> Bookings, event types and calendar credentials. Recovery also needs the
> original application key. External calendars are excluded.
>
> Last verified 09:00 · Last restore tested yesterday 16:00 · Next 10:00
>
> Storage refused the last upload. Check storage access, then retry.
>
> **Back up now** · Edit schedule · View recovery points

**Three records in the server catalog.** A worker identifies a host. A
service binds one recoverable instance to its approved source and worker.
Each service has one backup schedule, enabled state, work or other tier
and optional filter labels. An attempt belongs directly to a service
and records its original source, version, timing, result and snapshot.
Manual requests start as queued attempts. No tag-based scheduling or
separate job records. Storage tags never appear in this workflow.
Billing's DB and files form one service. The two Giteas are separate.

The approved profile in `homelab-infra` supplies the immutable service UUID
to the worker, server and NAS policy. The server never generates a replacement
when rebuilding its catalog. Allow one active service per worker/profile
pair and one owner per service UUID. Reject duplicate or conflicting bindings.

Choose from reported approved profiles. Flag previously known services
that disappeared. Keep the last known inventory when a host goes offline.
Unknown inventory stays unknown. No second expected-target list. Show the
next three times in Asia/Singapore and exchange timestamps in UTC. Keep IDs,
cron and sanitised diagnostics in details. No secrets or paths in the UI.

### Where existing controls go

| [Current pages](../frontend/src/routes.tsx) | Destination and behaviour |
| --- | --- |
| Dashboard, Targets, Jobs | **Services** and service detail. Choose an approved instance, test connectivity on its worker, edit or disable its schedule, back up now and follow that attempt. Show exclusions and recovery instructions. |
| Groups, Tags | Retire both editors. Optional labels filter Services only. No bulk editor or automatic inheritance. Account for dynamic membership, shared schedules, multiple calendars and policy differences before handover. |
| Runs | **Activity** and the same history filtered on service detail. Preserve links to failed, partial and archived attempts within the new catalog. |
| Options, Maintenance Jobs | **Settings** for theme, worker health and links to NAS monitoring. Retire the retention editor, file scans, cleanup scheduler and maintenance routes. Cleanup was the only maintenance job type (`backend/app/domain/enums.py`, retired). |

Service detail shows “Retention managed by homelab-infra” and links to
the policy and monitoring where available. A past verification or restore
test remains in history even after the snapshot expires.

Only a successful isolated drill can supply restore proof. Import its
receipt through a trusted local command matching service, source,
repository, snapshot and manifest digest.
Reject mismatches. A worker readback or browser click cannot create proof.
The web app cannot restore.

## One image, two modes

- **Server on Docker** runs the existing web app and its SQLite catalog.
  It records desired schedules, requests and reported results. It never
  opens source data, holds repository keys, starts a backup timer or
  issues maintenance instructions.
- **Worker on Docker, NAS and DMZ** runs the same backend image in worker
  mode, once per host with local data. No extra worker per application.
  Reuse APScheduler, the pilot lock and reconciliation (`backend/app/primary/worker.py`, consolidated into [worker.py](../backend/app/control/worker.py)),
  source-specific capture code, restic readback and offline recovery.
  Local approved profiles grant only the needed files and service access.
  No general Docker socket. A real writer pause requires bounded local
  resumption even when the worker dies. The lab lock alone cannot do that.

### One outbound exchange

Workers periodically call `POST /api/v1/worker/sync` over verified HTTPS.
Only this exact method and path use a revocable bearer token per host.
Bind identity to the token. Isolate this handler at ingress and in the
backend from [browser sessions](../docs/ACCESS.md) and metrics credentials.
Keep browser origin, role and CSRF checks unchanged. No inbound worker port.

- Send heartbeat, safe profile identifiers, applied revision and outstanding
  results. Return only this host's backup schedules, pending backup or probe
  requests with ID and expiry, and acknowledgements. Reject wrong owners,
  unknown profiles and arbitrary commands. Keep tokens out of logs.
- Use a local SQLite file for applied schedules and attempts awaiting
  acknowledgement. Persist the catalog identity and revision with the
  schedules. Apply newer changes atomically. A missing entry never cancels
  work. Only an explicit disable for that service from the bound catalog
  stops its schedule. On an empty, replaced or rolled-back catalog, keep
  running, flag the mismatch and reject changes. Restore the original
  catalog or reconcile the worker's applied schedules before rebinding it.
- Show edits as **pending** until acknowledged. An offline disable can
  leave backups running. Never reassign on timeout. Fence the former
  owner before changing assignment. Reject manual requests to offline
  workers. Expire undelivered requests and deduplicate retries by ID.
  Serialise each service's captures. Persist the occurrence before starting,
  reconcile uncertain writes and retry lost reports without another capture.

Reuse the [local textfile pattern](../backend/app/primary/barrier.py) for
worker heartbeat, verified source time and writer alarms. Test missing and
stale data with an evaluator outside Docker. A local file alone cannot
deliver an alert. Independent scraping and delivery are unproven. Retain
failure email on the server once per reported failure. It can be delayed
while the server is down.

## Backup bytes go directly to storage

A Docker VM outage must leave the data path usable. Test with that VM's
DNS, proxy and secret services unavailable too. Use one NAS destination,
with an isolated repository and key per worker. The current [store](../backend/app/primary/restic.py)
only accepts local paths. Try an existing storage endpoint if it enforces
private access and append-only writes. No such endpoint is established
by the audited declarations. Otherwise the one additional candidate is
a stock [rest-server](https://github.com/restic/rest-server) on the NAS,
with TLS, private repositories, append-only access and storage quotas.
It avoids a custom upload service and broad writable NAS mounts.
Count it explicitly in the footprint. Each worker gets a separately
initialised repository, password and storage login. Extra passwords on a
shared repository would still unlock the same history. Secondary copies
stay outside this app.

In milestone 2 add only the restic HTTPS backend required for this trial.
Use a trusted CA and separate storage credentials per host. Include the NAS
worker through the same restricted endpoint so it cannot bypass policy via
a writable directory. Keep offline keys and snapshot references separately.
On storage failure resume writers, fail visibly and retry at the next
scheduled opportunity. No indefinite spool or false success.

**DMZ decision deferred.** A compromised worker with its own restic key
could read historical DMZ data including deleted bookings and recordings,
and fill its quota. This reverses 025's no-key assumption. Use synthetic
data only. A real DMZ worker needs an explicit decision on that exposure
and narrow outbound routes to the server and storage. Neither route is
established. Keep the logging tunnel separate. Proceed with Docker and NAS
independently. No second upload mechanism in this plan.

## Retention lives in homelab-infra

Use the usual IaC delivery path to schedule stock restic on the NAS.
`homelab-infra` renders the following example into [restic keep flags](https://restic.readthedocs.io/en/v0.16.4/060_forget.html)
and task schedules. The values are illustrative.

```yaml
restic_retention:
  defaults:
    keep_within: 7d
    keep_daily: 30
    keep_weekly: 12
    keep_monthly: 12
    keep_yearly: 3
  maintenance:
    forget_schedule: "0 3 * * *"
    prune_schedule: "0 4 * * 0"
```

- **Daily**, run `restic forget` with the configured keep flags for each
  declared service in its worker's repository. The worker writes one stable
  tag, `service=<instance-uuid>`. Use `--tag "service=$service_id" --group-by tags`
  so services with different backup frequencies retain their own history.
  UI labels never affect retention.
- **Weekly**, run `restic prune` once per repository to reclaim unused space.
  Schedule it away from captures and respect restic locks.
- **Access.** Only the NAS maintenance account gets deletion rights and can
  read all repositories. Keep credentials outside Git. Workers can read
  and append only in their own repository. The console holds no repository
  keys and cannot trigger cleanup.

**Verification is separate.** Validate exports before upload where possible,
verify each new snapshot by reading it back, run periodic isolated restore
tests and alert on failures. Monitor NAS space and maintenance through
existing infrastructure monitoring.

Restic applies the same time and calendar rules regardless of verification
status. A failed check can leave a snapshot that counts toward retention,
and a tested copy can expire. This replaces the earlier proposal to pin
verified snapshots or suspend expiry based on application evidence. No
custom retention engine, hold mechanism or mandatory preview.

## Delivery order and evidence

Use isolated fixtures throughout. Follow [the repo verification ladder](../AGENTS.md#verification-economy),
record results here and pause at each milestone. Keep exact drills scoped
to the affected path. No live changes in this plan.

1. **Invoice Ninja only.** Use a fresh disposable catalog, one server, one
   worker and local restic. Build Services and detail only. On desktop and
   phone test the connection, change a schedule, follow a manual backup to
   verified readback and match a drill receipt. Changing a label must leave
   the schedule and stable snapshot tag intact. Deny viewer edits, probes
   and captures. Reject wrong credentials, a second owner and unknown
   profiles. Stop the server and restart the worker. Verify the scheduled
   capture and local heartbeat.
   Connect an empty replacement catalog and prove the schedule and
   service UUID survive.
   Reconnect the original, lose an acknowledgement and count one result.
2. **Docker and NAS.** Use the same image with separate state and credentials.
   Prove readback, quotas and denied overwrite, deletion and cross-host
   reads on disposable storage. Stop the Docker VM through a due time. NAS must
   capture and verify independently. Test pending disable, duplicate click,
   storage outage, stale alerts and recovery without the server catalog.
   In a disposable repository with two services, apply the native restic
   policy, prune and restore a retained backup from each service.
   No DMZ access decision is needed for this milestone.
3. **Prove the work coverage and simplify the rest.** Port the two Gitea
   instances, Vaultwarden, Cal.com and Speakr first, then Standard Notes,
   Paperless and Monica. Exercise capture through the real worker and
   storage together, including interrupted publication and writer recovery.
   Repeat the [application assertions](025-work.md), protect historical
   Vaultwarden and Audiobookshelf evidence and reconcile all [21 plugins
   and operator controls](025-audit.md) before retiring replaced paths.
   Test the DMZ role in isolation through a Docker outage. Finish Activity
   and Settings, including externally managed retention, archived history,
   email and monitoring links. Verify desktop and phone.

**Replacement sequence.** Develop on a separate branch against disposable
state. Leave plugin modules and existing coverage intact during the first
two milestones. Run only the new application in its fixture. In milestone 3
map each old control and test to its replacement or an explicit gap before
removing old routes, tag dispatch and SSH code together. Ship one interface.
No compatibility routes, catalog import or automatic conversion. Preserve
original catalogs, schedules, histories and media on their own installations.
Never move an unmapped workflow. No live handover is part of this plan.

**Review disposition.** Neon supported local workers and NAS-owned
retention with revisions. The subsequent operator decision adopts native
restic retention and keeps verification independent of expiry.

## Milestone 1 results (Invoice Ninja · isolated)

Implemented on branch `feat/026-workers-services` without altering existing
plugins, legacy routes, or existing backend/frontend unit coverage.

### What was built

- **Central server catalog & API** (`backend/app/control/{access,catalog,cli,schemas,server}.py`):
  - Three-record SQLite catalog (`workers`, `services`, `attempts` plus
    `catalog_meta` holding the immutable `catalog_id` and monotonic `revision`),
    strict `PRAGMA foreign_keys=ON`, and immutable attempt-owner trigger.
  - Strict credential isolation in `ControlAccessMiddleware`: browser sessions
    (proxy token, actor, role, expiry, exact Origin, CSRF; viewer read-only),
    exact `POST /api/v1/worker/sync` per-worker bearer token from
    `HB_WORKER_TOKENS_FILE`, and separate `/metrics` bearer token.
  - No backup timers, source reads, repository keys, retention engine, or
    restore endpoints on the server.
  - Trusted local CLI receipt importer (`python -m app.control.cli import-receipt`)
    requiring exact `service_id`, `source_id`, `repository_id`, `snapshot_id`,
    and `manifest_digest` match before recording `restore_tested_at`.
- **Autonomous local worker** (`backend/app/control/worker.py`, `backend/app/primary/restic.py`):
  - Local SQLite state (`worker_state.db`) persisting `catalog_id`,
    `applied_revision`, `local_schedules`, and `local_attempts` outbox.
  - APScheduler loads persisted schedules locally and runs due Invoice Ninja
    captures and atomic Prometheus textfile heartbeats (`worker_heartbeat.prom`)
    even when the central server is stopped and the worker is restarted.
  - Commits to pinned `restic 0.16.4` with the stable `service=<service_id>`
    snapshot tag, verifies readback (`inspect_snapshot` + `verify_members`),
    and leaves schedules/tags untouched when UI labels change.
  - Detects empty, replaced, or rolled-back/divergent equal-revision catalogs
    and keeps local schedules running without mutation.
- **Service-first UI** (`frontend/src/console/{api,console.css,ConsoleShell,ServicesPage,ServiceDetailPage,ConsoleApp}.tsx`):
  - **Services** home: work and overdue services first, host status, scope,
    last verified copy, restore-tested copy (preserving older tested copies when
    newer backups arrive), next run in `Asia/Singapore`, missing expected host
    and unscheduled profile alerts, label/status filtering, and one-click backup.
  - **Service detail**: scope, exclusions, recovery prerequisites,
    `Retention managed by homelab-infra`, next 3 runs in `Asia/Singapore`,
    inline schedule + labels editor with worker sync acknowledgement indicator,
    live connection test and manual backup tracking, and recovery points/activity.

### Astra review disposition

Astra (`gpt-6.3-astra`) reviewed commit `d1ba7cf` and found real, verifiable
bugs that were all fixed and covered by regression tests in
`backend/tests/test_control_m1.py`:

- **Fixed (P0):** Reconciliation now marks the pending attempt `reconciled = 1`
  so subsequent captures always take fresh snapshots instead of reusing the
  reconciled snapshot.
- **Fixed (P1):** Server ACKs only terminal (`verified`/`failed`) attempt
  reports; verified backup reports require complete snapshot/digest metadata;
  conflicting terminal replays are rejected (`409`); skipped schedule
  directives no longer advance `applied_revision`; divergent equal-revision
  directives from a rolled-back catalog flag `catalog_mismatch`; duplicate
  request deliveries are guarded via `INSERT OR IGNORE` `rowcount`; outbox
  reports are batched at 200 per sync; worker enforces verified `https://` by
  default (with explicit `allow_insecure_loopback` for local fixtures only).
- **Fixed (P2):** Worker error messages are mapped from fixed `error_code`
  values so arbitrary paths cannot leak to the UI; pending disables display
  `Pause pending — backups may continue` until acknowledged; outage test
  exercises real APScheduler startup and due firing from `worker_state.db`.
- **Scoped judgement (P1 fixture receipt):** Kept disposable fixtures fast by
  exercising real pinned `restic` offline `restore()` extraction and content
  verification in `milestone1_lab.py` and `test_control_m1.py` rather than
  booting a full Docker Invoice Ninja restart inside routine UI/unit tests.

### Verification evidence

- Backend static & focused integration gates:
  - `cd backend && .venv/bin/black --check app/control app/primary/restic.py tests/test_control_m1.py tests/milestone1_lab.py` -> 10 files clean
  - `cd backend && .venv/bin/isort --check app/control app/primary/restic.py tests/test_control_m1.py tests/milestone1_lab.py` -> clean
  - `cd backend && .venv/bin/mypy app` -> `Success: no issues found in 128 source files`
  - `cd backend && HB_RESTIC_BINARY=/tmp/hb-tools/usr/bin/restic .venv/bin/pytest -q tests/test_control_m1.py tests/test_primary.py tests/test_access.py tests/test_api/test_profile_privacy.py tests/integration/test_primary_restic.py` -> **52 passed** (0 skipped)
- Frontend unit, lint, build, and browser gates:
  - `cd frontend && npm test -- --run` -> **91 passed** (13 files: 87 existing + 4 new Milestone 1 console tests)
  - `cd frontend && npm run lint` -> clean (0 errors, 0 warnings)
  - `cd frontend && npm run build` -> clean (`dist/assets/index-*.js` 415.73 kB / 126.53 kB gzip, no bundle-size warning)
  - `cd frontend && HB_RESTIC_BINARY=/tmp/hb-tools/usr/bin/restic npx playwright test --config=playwright.m1.config.ts` -> **2 passed** (desktop 1440×960 light + phone 390×844 dark, 0 console/page/HTTP errors, <=1px horizontal overflow, screenshots visually verified)

### Limits of Milestone 1 evidence

- Uses disposable SQLite catalogs, synthetic Invoice Ninja fixture data, and a
  local pinned `restic 0.16.4` repository.
- No live services, schedules, or Proxmox jobs were modified.

## Milestone 2 results (Docker and NAS · isolated)

### What was built

- **Verified HTTPS `rest:` backend** ([restic.py](../backend/app/primary/restic.py)):
  - Supports both `local:` and `rest:https://` with mandatory `--cacert` CA
    verification, credentials injected exclusively via scrubbed subprocess
    environment (`RESTIC_REPOSITORY`), zero credentials on CLI argv,
    `verify_on_init=False` for worker startup during storage outages, and
    `StorageRefusedError` classification.
- **Export capture & worker CLI mode** ([worker.py](../backend/app/control/worker.py), [cli.py](../backend/app/control/cli.py)):
  - Added `LocalExportProfile` reusing `app.primary.exporter`, `writer_barrier`,
    and `read_export`, plus `homelab-backup worker --profiles-file ...` so the
    same backend image runs in both `server` and `worker` modes.
  - Serialised host scratch leases across concurrent services, persisted source
    version before upload for upgrade-safe reconciliation, and emitted per-service
    expected intervals in `worker_heartbeat.prom`.
- **External Prometheus alert rules** ([workers.rules.yml](../deploy/monitoring/workers.rules.yml), [workers.test.yml](../deploy/monitoring/workers.test.yml)):
  - Validated with real `promtool` (v3.17.0) covering Docker host disappearance,
    stale heartbeats, per-service overdue verified cuts, never-verified enabled
    services, catalog mismatch, and writer resume alarms.

### Astra review #2 disposition (`546dbfc..629cacd`)

Zero P0 findings. Fixed all verifiable P1/P2 findings with regression tests in
`backend/tests/test_control_m2.py`:

- Loaded `--profiles-file` in `homelab-backup worker` CLI and deferred remote
  identity checks (`verify_on_init=False`) so storage outages never block boot.
- Terminated interrupted `running` attempts atomically on reconciliation so
  manual backups cannot be permanently blocked with `409`.
- Validated profile-to-source UUID and service bindings at registration.
- Serialised host scratch access across concurrent services via `_scratch_lock`.
- Persisted `capture_id` + `source_version` prior to staging for restart cleanup
  and upgrade-safe reconciliation; updated alert rules to evaluate each enabled
  service against its actual scheduled interval + verification grace.
- **Scoped judgement:** Milestone 2 used a disposable in-process TLS 1.3 REST v2
  server ([rest_server_lab.py](../backend/tests/rest_server_lab.py)) mirroring
  `restic/rest-server --private-repos --append-only` and quotas; live stock
  `rest-server` container deployment remains a pre-handover infrastructure check.

## Milestone 3 results (Work coverage, unified console & retirement · isolated)

### What was built

- **All 8 work services exercised through `LocalWorker` + verified HTTPS append-only storage**
  ([test_control_m3_work.py](../backend/tests/test_control_m3_work.py)):
  - Tier 1: **Docker Gitea**, **NAS Gitea**, **Vaultwarden (NAS)**, **Cal.com (DMZ)**, **Speakr (DMZ)**.
  - Tier 2: **Standard Notes (Docker)**, **Paperless-ngx (Docker)**, **Monica (Docker)**.
  - Verified stable `service=<uuid>` snapshot tags, cooperative writer resumption,
    DMZ worker autonomy through a Docker VM outage, historical Vaultwarden archive
    preservation, deduplicated redacted failure email via FastAPI `BackgroundTasks`,
    and catalog-less offline extraction (`read_export`) + wrong-source rejection.
- **Complete three-screen service-first console** (`frontend/src/console/`):
  - **Services** (`/`), **Service Detail** (`/services/:serviceId`), **Activity** (`/activity`),
    and **Settings** (`/settings`), with zero legacy editors, zero retention cleanup UI,
    and `/api/v1/worker/sync` explicitly blocked (`404`) at browser ingress (`frontend/nginx.conf`).
- **Retired superseded paths & shipped one interface**:
  - Switched `backend/app/main.py` to `create_server_app` using a distinct default
    catalog filename (`/app/db/homelab_backup_control.db`) that refuses to initialize
    inside any unrelated/legacy database.
  - Removed legacy web routers (`backend/app/api/*`), tag-dispatch scheduler/models/services
    (`backend/app/models/*`, `backend/app/services/*`, `backend/app/core/{db,scheduler,capture,target_locks}.py`),
    SSH pull execution (`backend/app/primary/pull.py`), Plan 025 billing-only pilot
    (`backend/app/primary/worker.py`), and all legacy frontend pages (`Dashboard`,
    `Targets`, `Jobs`, `Groups`, `Tags`, `Runs`, `MaintenanceJobs`, `Options`).
  - Preserved all **21 backup plugin modules** under `backend/app/plugins/` and
    verified their discovery, JSON schemas, secret `writeOnly` privacy, and
    `restore_capability` declarations in [test_plugins_inventory.py](../backend/tests/test_plugins_inventory.py).

### Reconciliation of 21 plugins and legacy operator controls

| Legacy control / plugin group | Disposition in Plan 026 | Remaining gap before live handover |
| --- | --- | --- |
| Dashboard, Targets, Jobs | Replaced by **Services** and **Service Detail** (direct per-service schedule, probe, manual backup, recovery points). | Real host profile bindings via `homelab-infra`. |
| Groups, Tags | Retired editors; replaced by optional UI-only filter labels (never affect schedules or restic tags). | Confirm no live job depends on dynamic tag/group expansion. |
| Runs | Replaced by **Activity** (server-side status/host/archived filters) + Service Detail history. | Preserve legacy run DB on original installations. |
| Options, Maintenance Jobs | Replaced by **Settings** (theme, worker health, external retention & monitoring links, failure email status). Retention/pruning moved to stock restic on NAS via `homelab-infra`. | Deploy NAS `rest-server` + IaC `forget`/`prune` timers. |
| SSH pull (`app/primary/pull.py`) | Retired; replaced by outbound-only HTTPS `LocalWorker` per host. | Provision per-host worker tokens and TLS CA. |
| Work services (Invoice Ninja, Docker/NAS Gitea, Vaultwarden, Cal.com, Speakr, Standard Notes, Paperless, Monica) | Exercised through `LocalWorker` + HTTPS append-only restic + `writer_barrier`/`online_dump` + offline extraction; Plan 025 container drills (14/14 + 2 billing) recorded on `feat/025-backup`. | Repeat real container-restart application assertions against live versions & volumes before replacing existing jobs; DMZ key-exposure decision still required before live DMZ cutover. |
| Preserved 21 plugins (`audiobookshelf`, `bazarr`, `calcom`, `gitea`, `hindsight`, `homelab_backup`, `invoiceninja`, `jellyfin`, `lidarr`, `mysql`, `pihole`, `postgresql`, `profilarr`, `prowlarr`, `radarr`, `readarr`, `sftpgo`, `sonarr`, `termix`, `vaultwarden`, `wordpress`) | All 21 plugin modules preserved under `backend/app/plugins/`; schema/discovery/privacy verified in `test_plugins_inventory.py` and `test_plugin_schema_privacy.py`. Historical Vaultwarden & Audiobookshelf evidence protected via service archiving. | Port non-work services individually to approved `LocalWorker` profiles when qualified; keep `wordpress` retired. |

### Astra review #3 disposition (`f90136e..d41fd2d`)

Zero P0 findings. Fixed all verifiable P1/P2 defects with regression tests in
`backend/tests/test_control_m3_work.py`:

- Cancelled undelivered queued requests atomically during `archive_service` and
  excluded archived services from dispatch.
- Rechecked persisted local schedule after acquiring `_scratch_lock` so an
  archive/disable acknowledged while waiting cannot launch a stale capture.
- Dispatched SMTP failure notifications via FastAPI `BackgroundTasks` after DB
  commit so slow SMTP never blocks the event loop.
- Stopped resending already-acknowledged archived directives so removing an
  archived profile never stalls future schedule revisions.
- Surfaced `Archive pending — backups may continue` until worker acknowledgement.
- Applied Activity status/host filters server-side and linked archived services
  from Settings to Activity.
- Constrained service display names to safe characters (no path/control chars)
  and switched the default control DB filename to `homelab_backup_control.db`
  with refusal on unrelated existing SQLite schemas.
- **Container-restart application proof (closing Astra #3 P1 #4):** Restored and ported [restore_lab.py](../backend/tests/restore_lab.py), [test_billing_drill.py](../backend/tests/integration/test_billing_drill.py), and [test_work_drill.py](../backend/tests/integration/test_work_drill.py) onto Plan 026's `LocalWorker` + `ServerCatalog` + verified HTTPS append-only `AppendOnlyRestServer` + stable `service=<uuid>` snapshot tags + `homelab-backup import-receipt`. Executed all **8 work services (9 full isolated container restores & restarts)** on fresh disconnected rootless Docker daemons (`POST_DRILL_CONTAINERS=0`, `POST_DRILL_VOLUMES=0`, `POST_DRILL_NETWORKS=0`):

| Service | Worker host | Source cut UTC | Snapshot prefix | Payload / size | Capture (s) | Recovery / restart (s) | Verified assertions |
| --- | --- | --- | --- | ---: | ---: | ---: | --- |
| Invoice Ninja (rev 1) | `docker` | `2026-12-30T05:11:40Z` | `443532d152f8` | 489,886 | 18.56 (4.85s pause) | 55.70 (restarted) | Real APScheduler, offline `--network none` `hb-reader-lab:026`, totals/docs/logo survive restart, missing doc rejected, `import-receipt` |
| Invoice Ninja (rev 2) | `docker` | `2026-12-30T05:12:00Z` | `6b730248f73d` | 489,886 | 16.56 (4.86s pause) | 49.97 (restarted) | Wrong repo password & wrong app key rejected, swapped rev-1 doc & missing doc rejected, survives restart, `import-receipt` |
| Cal.com | `dmz` | `2026-12-30T05:22:04Z` | `f6c69b8d4d52` | 591,550 | 62.84 | 74.65 | Online PG dump, bookings/events & encrypted credential after restart, `import-receipt` |
| Docker Gitea | `docker` | `2026-12-30T05:24:26Z` | `ecb7d8cc55e1` | 2,437,120 | 38.87 | 26.95 | `writer_barrier`, private issue/clone/LFS/release/hook/keys/registry after restart, `import-receipt` |
| NAS Gitea | `nas` | `2026-12-30T05:25:35Z` | `14ccc18aebda` | 2,437,632 | 40.03 | 31.42 | `writer_barrier`, independent repo + offline Git bundle page + packages, `import-receipt` |
| Standard Notes | `docker` | `2026-12-30T05:31:37Z` | `daf00b051dd4` | 61,440 | 62.83 | 36.85 | `writer_barrier`, Protocol 004 client (`5acfff17...`) decrypts note & linked file, `import-receipt` |
| Paperless-ngx | `docker` | `2026-12-30T05:33:21Z` | `7b71433a6438` | 8,077 | 52.34 | 59.30 | `writer_barrier`, full-text body search & original file SHA-256 after restart, `import-receipt` |
| Monica | `docker` | `2026-12-30T05:35:16Z` | `57f526e738a4` | 32,440 | 85.20 | 33.12 | `writer_barrier`, owner/contact/activity/date/attachment after restart, `import-receipt` |
| Speakr | `dmz` | `2026-12-30T05:37:18Z` | `2d30499643be` | 2,191,360 | 26.36 | 27.95 | `writer_barrier`, authenticated API transcript, WAV SHA-256 & pending chunk, `import-receipt` |

- **Remaining live pre-handover gates:** Real NAS `restic/rest-server` + OpenBao credentials + native NAS `forget`/`prune` + external Prometheus scrape (handed off to `homelab-infra`), live production-volume Invoice Ninja pilot before retiring any existing schedule, and the DMZ key-exposure decision.

### Final verification evidence (all milestones)

- **Backend static gates:** `black --check`, `isort --check`, `mypy app` (`Success: no issues found in 77 source files`).
- **Backend test suite:** `HB_RESTIC_BINARY=/tmp/hb-tools/usr/bin/restic .venv/bin/pytest -q` — **229 passed in 313.37s** (M1, M2, M3, 128 MiB restic reconciliation, `promtool` v3.17.0 worker rules, 21-plugin inventory & schema privacy, core artifacts/barriers/offline-kit/versioning/hygiene).
- **Frontend gates:** `npm test -- --run` (**10/10 passed**), `npm run lint` (0 errors/warnings), `npm run build` (`431.33 kB` JS / `128.80 kB` gzip, `29.88 kB` CSS / `6.90 kB` gzip), and Playwright `npm run test:browser` (**2/2 passed** across **Services**, **Service Detail**, **Activity**, and **Settings** on both desktop 1440×960 light and phone 390×844 dark with visually inspected screenshots).
