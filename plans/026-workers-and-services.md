# 026 · Local workers and a service-first console

**Proposed.** Planning only. [Plan 025](025-homelab-backup.md) records isolated
results. This changes the direction for the next build. It changes no running
job, permission, network route or data. Keep both installations and Proxmox.

**Product test.** Open Cal.com, see what is protected, change the schedule,
start a backup, follow it and find the last tested copy, all on one page.
With the Docker VM off, DMZ and NAS must still make verifiable backups when
their sources and storage are reachable. If either test fails, the design
has missed the point.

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

**Example detail, illustrative data**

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

Offer the approved service instances from host configuration. Choosing
Cal.com already identifies the host, recipe and approved profile. Preview
the next three times in the selected timezone and show when the host has
applied the change. A viewer can inspect but cannot edit or start a backup.
Raw cron, IDs, digests and sanitised diagnostics belong in details. No raw
configuration, passwords or paths in the browser.

- **Activity** is the same history across services, with filters and direct
  links. Keep failed, partial and archived history. Search from the service
  page first. Show the actual attempt after a manual request.
- **Settings** contains host health, storage status, defaults, maintenance
  and retention preview. Put per-service overrides, holds and recovery
  instructions with the service. Keep readback and application proof
  distinct. No web restore or encrypted expiry.
- Replace organisational groups and tags with optional labels for filtering
  and explicit bulk actions. A bulk schedule edit previews the named list
  and writes the individual schedules. Adding a label later starts nothing.
  No automatic inheritance. Flag any current dependency on dynamic groups,
  multiple calendars or distinct retention rules before considering handover.

**Actual model change.** One service record per recoverable instance, e.g.
Gitea on Docker and Gitea on NAS have distinct stable identities. Bind each
to one approved physical source and host. Give it a direct schedule, timezone,
enabled state, priority, retention choice and optional labels. A composite
capture such as billing covers its DB and files together. Attempts belong
directly to the service and retain their original source, version, timing
and outcome. Link proof to the exact immutable snapshot. No hidden target,
tag or job creation, membership expansion or second table of user-facing
jobs. Host ownership comes from trusted configuration, never a browser path.

Build with a fresh disposable catalog and replace the old navigation,
dispatch and tests together. No aliases, parallel APIs, import shims or
automatic conversion. Original catalogs and media remain untouched.
Inventory each old schedule, ownership, history and recovery path before
any future cutover. An unmapped workflow stays on its existing installation.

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

**One outbound HTTPS exchange** per worker at a short interval carries
heartbeat, applied schedule revision and outstanding results. The reply
contains that host's desired schedules and any pending manual requests or
connection tests. Use one revocable credential per host and verified TLS.
The server scopes reads and reports to that host. Workers refuse unknown
profiles, wrong owners and arbitrary commands. Authentication material
stays outside UI and logs. No inbound worker ports or separate queue.

Keep the last applied schedules and unacknowledged attempts in a small
local SQLite file. Apply newer revisions atomically. The server shows
**pending** until acknowledged. Lost contact leaves the prior schedule
running, even after restart. A requested disable is not a confirmed stop.
Never reassign by heartbeat timeout. Stop and fence the old owner before
changing assignment. Reject manual requests on a known offline worker.
Expire undelivered requests, deduplicate by request ID and report uncertain
outcomes honestly. Keep one local execution per service, collapse duplicate
scheduled occurrences and reconcile an interrupted write before another
capture. Retry reports without repeating capture. The UI becoming unavailable
cannot block a writer resuming.

## Backup bytes go directly to storage

A Docker outage must leave the data path usable. Use one NAS destination,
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

**DMZ tradeoff.** A worker that verifies with restic can read and decrypt
its own history. This changes 025's assumption of no repository key there.
It must have no access to other histories or NAS administration. Two narrow
outbound paths would be needed, to the server for control and to storage
for backup. Neither route is established. Do not reuse the logging tunnel.
If DMZ key exposure or either route is unacceptable, leave DMZ rollout
blocked and revisit only that path. Do not silently grant access or add
another transfer mechanism. Keep independent offline keys and snapshot
references. On storage failure resume writers, fail visibly and retry on
the next scheduled opportunity. No indefinite spool or false success.

## Delivery order and evidence

Use isolated fixtures throughout. Follow [the repo verification ladder](../AGENTS.md#verification-economy),
record results here and pause at each milestone. Keep exact drills scoped
to the affected path. No live changes in this plan.

1. **One complete service.** Start with Invoice Ninja. Change the model,
   server, Docker worker and service screen together. Exercise a real
   schedule and one-click backup through the local worker, including a
   source probe, pause, history, receipt and restart-tested recovery.
   Desktop and phone must finish without visiting an entity-management
   page. Change a label and prove the schedule stays put. Reject a viewer
   edit and a second owner. Kill the server, restart the worker, observe
   a scheduled backup and report it once on reconnect.
2. **Prove host independence.** Use the same image with separate state and
   credentials on three simulated hosts. Prove storage access and denied
   overwrite, delete and cross-host reads before trusting the new path.
   Stop Docker through a due time. NAS and DMZ must capture and verify
   independently. Test an offline disable, lost ACK, duplicate click,
   storage outage and wrong host report. Verify stale alerts outside the
   failed process. Confirm offline recovery without the server catalog.
3. **Prove the work coverage and simplify the rest.** Port the two Gitea
   instances, Vaultwarden, Cal.com and Speakr first, then Standard Notes,
   Paperless and Monica. Exercise capture through the real worker and
   storage together, including interrupted publication and writer recovery.
   Repeat the [application assertions](025-work.md), protect historical
   Vaultwarden and Audiobookshelf evidence and reconcile all [21 plugins
   and operator controls](025-audit.md) before retiring replaced paths.
   Test bulk changes, retention preview, archived history and maintenance
   on desktop and phone. List any unsupported case explicitly. No job
   moves as a result of an isolated success.
