# 025 · One console, local backup execution

**Milestone 1 complete · 30 December 2026.** [Audit and measurements](025-audit.md)
select `078d970` for development and restic for the isolated billing pilot.
Milestone 2 is in progress in [the isolated billing pilot](../docs/OFFLINE-KIT.md). No job is ready to move.
Keep both installations, their schedules and Proxmox protection running.
This plan authorizes no live access, deployment, downtime or deletion.

## Mandatory rule — no overengineering

For each new moving part, name the real workload, the failure it prevents
and why a simpler option fails. If there is no concrete answer, leave it out.
Before removing a capability, identify the affected services, operator
workflows and recovery evidence. Fewer lines or containers alone never
justify losing coverage or controls.

Use one codebase, one backend image, one UI and one schedule owner per
source. Reuse existing plugins, SQLite and monitoring where they work.
No broker, automatic failover, separate publisher or fleet of agents
synchronising schedules. The app owns one encrypted primary backup.
The operator owns second-location copies, off-site keys and site-loss alerts.

## Starting point

| Reference | Use | Limit |
| --- | --- | --- |
| v0.4.4, `eea3d13` | Compare against its 21 plugins and management workflows | Plugin presence alone cannot establish recovery |
| Safety branch, `078d970` | First candidate for development. Keeps the 21 plugins and adds access, history, mount and retention safeguards | Requires new profile bindings. Web scheduler blocks Gitea, Vaultwarden and retired WordPress |
| V2, `37aefd1` and `723accc` | Reuse proven parts of billing capture, readback, the offline reader and recovery UI selectively | Scheduled capture is synthetic. Billing runs in a lab |

Pause the rewrite. Audit the safety branch before adopting it. If it loses
essential workflows, start from v0.4.4 and apply individual repairs. No
wholesale merge, automatic migration or compatibility layer. Carry the
[design rule](../AGENTS.md#mandatory-design-rule--no-overengineering) into
the selected development branch.

## How the hosts work together

The console on Docker manages targets, groups, tags, schedules, manual runs,
retention policy and history. One local worker on Docker owns scheduling,
credentials, capture and verification. The UI accepts reviewed source IDs
only. Keep secrets, Docker sockets, shell commands and restore authority out
of the web process. No per-host management database.

| Location | Simplest candidate to test | Recovery proof |
| --- | --- | --- |
| Docker VM | Use existing database/API access and narrow read-only mounts. Coordinate Invoice Ninja MySQL and files at one consistent point | Invoice, total and original document survive restart |
| TarkilNAS | Pull fixed exports of Vaultwarden and NAS Gitea through restricted local helpers | Vault item and attachment, repository and package |
| DMZ VM | Trusted side initiates a restricted SSH pull. Run the PostgreSQL 18 export locally for Cal.com and capture Speakr state with recordings | Booking, transcript and matching recording |
| Other hosts | Prefer an existing complete native export or authorised remote read | Test the service-specific result before adding infrastructure |

A helper runs one named export on demand and exits. It gets only the access
needed for that task. No general shell or unrestricted Docker socket.
Stream DMZ output to the trusted side for encryption. Leave no repository
credentials, general NAS mount or durable backup archive in the DMZ.
Verify the permitted route separately from the logging tunnel.

**Outage tradeoff.** Losing the web UI leaves scheduling intact. Losing the
Docker VM pauses centrally initiated jobs, including NAS and DMZ pulls.
Before moving any job, compare that outage with its loss budget. If a
critical source must keep running, retain a single host-local schedule
with read-only status in the console. Never run both schedules. Show who
owns the job and when its last verified backup becomes overdue.

## Delivery order

One milestone at a time. Record the result and limitations before moving on.

1. **Audit before code.** Produce one table covering all 21 plugins, missing
   work services and their prerequisites against `homelab-infra@5e19c473`.
   Record host, data, access method, declared and tested versions, consistency
   and pause needs, key requirements, restore evidence, coverage gaps and
   keep/repair/add/defer decision. Separate declarations, historical drills
   and current live evidence. Include a short list of operator controls at
   risk. Confirm the development base and the smallest safe changes for
   Gitea and Vaultwarden. Keep WordPress retired.

   Choose one storage model. Compare public-key encrypted files against
   restic using expected volume, readback, retention and recovery cost.
   Revalidate file retention against encrypted artifacts. For restic,
   separate append from prune authority and measure inventory reads.
   Identify who can recover repository and application keys offline,
   including earlier versions. Record unknown sizes and limits explicitly.

   **Result.** [44 rows](025-audit.md#what-the-audit-covers) cover both
   21-plugin trees, 20 work scopes and 12 foundations. [Local measurements
   and commands](025-audit.md#verification) show that full readback scales
   with retained history. Verify each new point separately. NAS permissions,
   offline custody, actual volumes and acceptable pauses remain unknown.

2. **Prove the changed path.** Reuse the [billing results](024-v2/evidence.md#disconnected-kit).
   Test the selected scheduler, storage and offline recovery together using
   representative disposable data. Exercise the existing 64 MiB SQL and
   128 MiB bundle limits, retained history, disk exhaustion and interrupted
   publication. Recover known bytes without the UI, database or online vault.
   Check wrong keys fail. Measure pause and recovery time. Prove existing
   monitoring detects a missing scheduler and stale backup outside the
   failed host. Keep destructive expiry disabled in the pilot.

3. **Improve the UI.** Show work services first, newest verified backup,
   age, last restore test, failure reason and next action. Distinguish
   exported, verified and restore-tested. Exercise schedule edits, manual
   runs, groups, tags, history and retention preview on desktop and phone.
   Show pending or unavailable evidence honestly.

4. **Prove remote capture.** Test NAS and DMZ helpers in isolated fixtures.
   Prefer consistent online exports. If a pause is essential, bound it and
   provide host-side resumption even if the caller dies. Disconnect mid-run,
   confirm writers resume and alert if they do not. Reconcile uncertain
   writes before retrying. Demonstrate that a partial transfer earns no
   success and that loss of the central host behaves as documented.

5. **Expand work coverage.** Prioritise Cal.com, both Gitea instances,
   Standard Notes, Paperless, Monica, Speakr and their dependencies using
   the [service backlog](024-v2/rollout.md). Before any separately authorised
   handover, preserve each existing job until its replacement has a matching
   version drill and a verified capture from the intended source. Record
   rollback and maintain one schedule owner. Protect the historical
   [Vaultwarden and Audiobookshelf coverage](007-coverage-ledger.md) in
   particular. Test holds, surviving generations and interrupted deletion
   before enabling any expiry.

## Review disposition

Neon requested revisions to the first draft. This proposal drops remote
schedule synchronisation, identifies a starting branch, moves storage and
key custody into the audit, tests missing-job alerts earlier and protects
existing coverage. The [Speakr investigation](research/speakr.md) supports
trying a fixed export first. A plugin passing the safety branch's privilege
filter still needs its actual mounts and network access checked.
