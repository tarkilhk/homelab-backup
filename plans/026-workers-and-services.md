# 026 · Local workers and a service-first console

**Proposed.** Planning only. [Plan 025](025-homelab-backup.md) records isolated
results. This changes the direction for the next build. It changes no running
job, permission, network route or data. Keep both installations and Proxmox.

**Ownership.** Homelab Backup schedules captures, verifies each new point
and reports recovery evidence. `homelab-infra` owns retention policy and
NAS scheduling. **Plan 026 tests restic policy selection by dry run only.**
Actual removal and pruning are limited to a separate disposable recovery
exercise. No cleanup service or application-side retention engine.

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
| Options, Maintenance Jobs | **Settings** for theme, worker health and links to NAS monitoring. Retire the retention editor, file scans, cleanup scheduler and maintenance routes. [Cleanup is the only maintenance job type](../backend/app/domain/enums.py). |

Service detail shows “Retention managed by homelab-infra” and links to
the policy and monitoring where available. No UI override or hold switch.
A hold must be enforced where expiry runs.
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

The future NAS tasks use the established IaC delivery path.
The input is an infrastructure variable rendered into [restic 0.16.4
flags](https://restic.readthedocs.io/en/v0.16.4/060_forget.html).
Restic does not consume this YAML directly. The values below illustrate
sizing and cadence. No live deletion settings have been selected.

```yaml
restic_retention:
  defaults:
    keep_within: 7d
    keep_daily: 30
    keep_weekly: 12
    keep_monthly: 12
    keep_yearly: 3
  maintenance:
    forget_dry_run: true
    forget_schedule: "0 3 * * *"
    prune_enabled: false
    prune_schedule: "0 4 * * 0"
```

- **Who can delete.** Only a separate NAS maintenance account would run
  destructive restic commands locally. It would need read, write, delete
  and each repository password, so it could read all three histories.
  Supply secrets outside Git. Each worker knows only its own
  key and append-only login. The server has neither. No worker or server
  receives a raw repository mount or the maintenance credentials.
  No privileged network endpoint or third application mode.
- **Which snapshots belong together.** The [pilot](../backend/app/primary/restic.py)
  backs up a staging directory without a service tag. On new captures write
  one stable restic tag `service=<instance-uuid>` from the approved binding.
  Renames, container IDs, display labels and software versions never affect
  this tag. Bind every service to its declared repository. Require the
  canonical UUID before constructing a selector. Reject empty values,
  commas and whitespace. For each declared repository and service, use
  `restic forget --dry-run --tag "service=$service_id" --group-by tags`
  with the rendered keep flags. Never use a repository-wide default sweep.
  Leave untagged and unknown history untouched. Restic matches a tag even
  when other tags are present. Use the group breakdown to spot ambiguity.
  If any matched group has extra tags, reject that service's selection.
- **Proposed cadence after rollout.** Daily `forget` removes snapshot
  references. Weekly `prune` reclaims unreferenced data once per
  repository. Use NAS local time,
  serialize maintenance and avoid active backups. Respect restic locks.
  Defer on contention and report failures. Never force an unlock. The keep
  rules combine. `keep_within` is relative to the latest non-future
  snapshot in each series. Calendar counts refer to periods with backups.
- **Why preview only.** The [worker](../backend/app/primary/worker.py)
  commits before readback. A failed verification can leave a snapshot
  that restic counts toward retention. An older restore-tested copy may
  fall outside all keep rules. A time window helps with bursts, but cannot
  distinguish verified points from [misleading snapshots](https://restic.readthedocs.io/en/v0.16.4/060_forget.html#security-considerations-in-append-only-mode).
- **Later rollout in homelab-infra.** Skip an entire service under hold.
  Before enabling real expiry the NAS must independently protect the
  [two newest verified points and latest restore-tested copy](025-audit.md#storage-decision-for-the-pilot)
  and reject ambiguous identity or suspect times. Stock keep flags alone
  cannot do this. Until then use `forget --dry-run` and leave scheduled
  `prune` disabled. Reconcile an uncertain forget before any prune.
- **Visibility.** Use host monitoring for space, task mode, failures and
  stale maintenance. Reuse the NAS textfile metrics pattern. No shared
  status mount or cross-host reports through worker sync. The UI reports
  historical backup evidence separately from current availability.

**Selection check with restic 0.16.4.** In one disposable repository, seven
hourly snapshots shared a host and path. Three had service A's tag, two
had B's, one had neither and one had both. Ran the following for each
service with the temporary repository and password supplied separately.

```sh
restic forget --dry-run --tag "service=$service_id" --group-by tags --keep-within 7d --keep-daily 30 --keep-weekly 12 --keep-monthly 12 --keep-yearly 3 --json
restic forget --dry-run --tag "service=$service_id" --group-by tags --keep-last 2 --json
```

The example kept all selected points. The second command was a diagnostic.
Only A's oldest point appeared as a removal candidate. Both queries matched
the extra two-tag group. Neither selected the untagged point. All seven
snapshot IDs were unchanged. This tested selection only.

**Review check.** Repeated A's diagnostic with `--group-by ''`. The
two-tag snapshot counted against A's two slots, selecting a second valid
A-only point for removal. Keep `--group-by tags` and reject mixed groups.
With `--group-by tags --keep-within 7d` alone, adding a point dated 2099
did not displace any of A's original points. The [pinned version](https://restic.readthedocs.io/en/v0.16.4/060_forget.html)
ignores future timestamps for duration rules. Neither probe deleted data.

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
   Preview retention for two synthetic services. Confirm isolation,
   exclusion of untagged points, rejection of ambiguous tags and skipping
   a held service. Show how an unverified snapshot can displace a verified
   one and how an older tested copy can be selected for removal.
   Separately repeat the [disposable recovery exercise](025-work.md#retained-generations)
   with an explicitly selected surplus snapshot ID. Restore protected
   survivors between forget and prune and again after prune. Never feed
   policy preview results into this destructive fixture.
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

**Review disposition.** Neon supported the direction with revisions to
`6aaaed3`. This draft narrows the first milestone, separates the DMZ
decision, specifies recovery after server loss and accounts for the old
controls. Bulk scheduling and per-service timezones are out of scope.
Neon's second review conditionally supported NAS-owned retention. The
revisions separate preview from deletion, fix identity ownership and
remove the status relay. The grouping and clock probes above explain
where the final proposal differs from the review.
