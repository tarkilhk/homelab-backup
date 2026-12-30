# 026 · Local workers and a service-first console

**Proposed.** Planning only. [Plan 025](025-homelab-backup.md) records isolated
results. This changes the direction for the next build. It changes no running
job, permission, network route or data. Keep both installations and Proxmox.

**Product test.** Open Invoice Ninja, see what is protected, change the
schedule, start a backup, follow it and find the last tested copy on one
page. Stop the server and restart the worker. The next backup must still
run. Later, turn off the Docker VM and prove the NAS worker continues
independently. The DMZ has a separate access decision below.

## What changed

[Plan 024](024-v2/pilot-and-product.md#m33--user-journeys) proposed a direct
service schedule and filtered activity. In [025](025-homelab-backup.md#milestone-3--operator-console)
we protected existing controls by retaining the old screens. The dashboard
improved, but [the browser exercise](../frontend/e2e/console.pw.ts) still
requires moving between Jobs, Runs, Groups and Tags. [Job.tag_id](../backend/app/models/jobs.py)
is mandatory and [dispatch](../backend/app/services/jobs.py) expands group and
target membership at execution time. Renaming those pages would preserve
the problem.

025 also centralised scheduling to avoid synchronising independent schedulers.
The [SSH lab](../backend/app/primary/pull.py) exercised fixed commands on
loopback. A Docker outage stopped all new pulls. We now choose **one owner
per service instance**, with its own local schedule. No backup SSH, remote
shells, shared SQLite, broker, dynamic placement, automatic failover or
replication. Remove the SSH execution path when the replacement passes the
equivalent failure and recovery cases. Keep the recorded results.

## Start with the service

**Services** is home. Show work and overdue services first, with scope,
host, last verified source time, last application test of that exact copy,
next run and one useful action. Keep an older tested point visible even
when a newer point exists. Show expected but unconfigured services as gaps.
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
Each service has one schedule, enabled state, work or other tier, retention
choice and optional filter labels. An attempt belongs directly to a service
and records its original source, version, timing, result and snapshot.
Manual requests start as queued attempts. No hidden tags or job records.
Billing's DB and files form one service. The two Giteas are separate.

Choose from approved profiles reported by expected hosts. Show hosts that
never reported, profiles without schedules and previously known services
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
| Options, Maintenance Jobs | **Settings** for theme, defaults, worker and storage health, maintenance status and policy preview. Keep service overrides on detail. Retire file scans, scheduled file cleanup and Run Cleanup for encrypted storage. |

An operator can mark a snapshot held on service detail. Preview uses
recorded snapshots, holds and proof. It cannot establish current availability,
enforce an external prune or delete anything. Only a successful isolated
drill can supply restore proof. Import its receipt through a trusted local
command matching service, source, repository, snapshot and manifest digest.
Reject mismatches. A worker readback or browser click cannot create proof.
The web app cannot restore.

## One image, two modes

- **Server on Docker** runs the existing web app and its SQLite catalog.
  It records desired schedules, requests and reported results. It never
  opens source data, holds repository keys or starts a backup timer.
- **Worker on Docker, NAS and DMZ** runs the same backend image in worker
  mode, once per host with local data. No extra worker per application.
  Reuse APScheduler, the [pilot lock and reconciliation](../backend/app/primary/worker.py),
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
  results. Return only this host's schedules, pending backup or probe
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
Count it explicitly in the footprint. Keep prune credentials with the
operator. [Append-only limitations](https://restic.readthedocs.io/en/stable/060_forget.html#security-considerations-in-append-only-mode)
still apply. Secondary copies stay outside this app.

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

## Delivery order and evidence

Use isolated fixtures throughout. Follow [the repo verification ladder](../AGENTS.md#verification-economy),
record results here and pause at each milestone. Keep exact drills scoped
to the affected path. No live changes in this plan.

1. **Invoice Ninja only.** Use a fresh disposable catalog, one server, one
   worker and local restic. Build Services and detail only. On desktop and
   phone test the connection, change a schedule, follow a manual backup to
   verified readback and match a drill receipt. Changing a label must leave
   the schedule intact. Deny viewer edits, probes and captures. Reject wrong
   credentials, a second owner and unknown profiles. Stop the server and
   restart the worker. Verify the scheduled capture and local heartbeat.
   Connect an empty replacement catalog and prove the schedule survives.
   Reconnect the original, lose an acknowledgement and count one result.
2. **Docker and NAS.** Use the same image with separate state and credentials.
   Prove readback, quotas and denied overwrite, deletion and cross-host
   reads on disposable storage. Stop the Docker VM through a due time. NAS must
   capture and verify independently. Test pending disable, duplicate click,
   storage outage, stale alerts and recovery without the server catalog.
   No DMZ access decision is needed for this milestone.
3. **Prove the work coverage and simplify the rest.** Port the two Gitea
   instances, Vaultwarden, Cal.com and Speakr first, then Standard Notes,
   Paperless and Monica. Exercise capture through the real worker and
   storage together, including interrupted publication and writer recovery.
   Repeat the [application assertions](025-work.md), protect historical
   Vaultwarden and Audiobookshelf evidence and reconcile all [21 plugins
   and operator controls](025-audit.md) before retiring replaced paths.
   Test the DMZ role in isolation through a Docker outage. Finish Activity
   and Settings, including retention preview, archived history, email and
   maintenance status. Verify desktop and phone.

**Replacement sequence.** Develop on a separate branch against disposable
state. Leave plugin modules and existing coverage intact during the first
two milestones. Run only the new application in its fixture. In milestone 3
map each old control and test to its replacement or an explicit gap before
removing old routes, tag dispatch and SSH code together. Ship one interface.
No compatibility routes, catalog import or automatic conversion. Preserve
original catalogs, schedules, histories and media on their own installations.
Never move an unmapped workflow. No live handover is part of this plan.

**Review disposition.** Neon supported the direction with revisions to
`6aaaed3`. This draft narrows the first milestone, separates the DMZ
decision, specifies recovery after server loss and accounts for the old
controls. Bulk scheduling and per-service timezones are out of scope.
