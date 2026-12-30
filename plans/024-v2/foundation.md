# M0 and M1 · Keep the last good point and recover without the controller

[Plan 024](README.md) · See [execution evidence](evidence.md) for local results and release limits. Test with synthetic data and local
disposable destinations. Backend paths are relative to `backend/app/` for
source and `backend/` for tests unless written from the repository root.

## M0 · Safety repairs to the current application

Deliver as small changes to the current release line. Leave Proxmox alone.
Do not introduce new support for old formats. Tackle destructive retention
first because it can remove evidence during an outage. Keep v1 model
names throughout M0. The [v2 vocabulary](../../CONTEXT.md) applies from M1.

### M0.1 · One retention decision for every path

**M0.1a · Suspend deletion.** Start with the [sole old copy](features/retention.md).
Freeze time and use a ten-day-old success under a seven-day policy.
Verify preview and apply report zero eligible deletions and an explicit
suspension reason. Put the veto at the shared service boundary. Cover
global and pair requests, post-capture cleanup and scheduled maintenance.
Temporarily reject removal of targets and jobs with history. Keep capture
running. Verify `nightly_retention_cleanup` also hits the shared veto.
Show the suspension reason and storage growth warning in Options and
maintenance results. Use a static warning while suspended. Disk probing
belongs in M0.3. Keep M0.1b and M0.1c close together because usage can
grow without bound while expiry is suspended.

Update `test_deletes_db_rows`, `test_deletes_artifact_and_sidecar`, dry runs
and preview expectations in the same change. Verify the bytes, sidecars
and history survive, even with two newer damaged files. Confirm no removal
was attempted. Test target and job removal with and without history,
including schedule ownership. Run the focused suite from `backend/` with
`.venv/bin/pytest -q tests/test_services/test_retention_service.py`.
Keep calendar selection tests separate. No full-store scan, schema change,
skill or new runner is needed for this veto. Ship M0.2a next.

**M0.1b · Preserve history.** Keep deletion suspended. In `core/db.py`
use versioned transactional schema changes. Archive targets and jobs
instead of deleting them or reparenting history. Remove destructive ORM
and database cascades, enforce foreign keys on every connection and bound
write contention. Exercise an orphan, interrupted change, pooled connection
and concurrent writers. Leave inconsistent data untouched.

Record deletion intent per copy before I/O, reconcile interrupted operations
and mark expiry only on confirmed removal. Preserve the sidecar when data
removal fails. Keep Run and TargetRun history. Use an expiry fixture to
prove protection queries exclude expired copies. Test archival and stable
history links. No v2 import is included.

**M0.1c · Restore safe cleanup.** Reopen each path only once it can enforce
the following rules. Keep manual apply unavailable until M0.2b enforces
operator identity.

- [x] In `services/retention.py`, separate the decision from removal. Group
  by source and store, union keeps across jobs and hold ambiguous ownership.
  Protect the two newest valid generations where available, the last proven
  point, explicit holds and active readers. Retries never count twice.
- [x] Validate file and sidecar identity, size and full digest before relying
  on a generation. Keep all candidates on any uncertainty, failed or overdue
  source, wrong mount, missing policy or unresolved deletion. Report held
  bytes and free space. Never weaken the floor to free space.
- [x] Use the same planner in `core/scheduler.py`, `api/settings.py` and
  Options. Preview lists IDs, sizes, reasons, observation time and policy
  revision. Bind manual apply to its preview. Reject stale decisions.
  Serialize with capture and readers. Recheck eligibility and file identity
  under lock. Reject changed files, directories, links and paths outside
  the root. Never use recursive removal.
- [x] Show item failures separately from capture success in maintenance,
  manual results and metrics. Update the README and Options description.
  Test zero, one, two and thirty generations, a failed month, overlapping
  jobs, calendar boundaries, missing sidecars, truncated files, equal-size
  corruption, concurrent holds, repeat execution and a crash between file
  and sidecar removal. Keep the [positive control](features/retention.md#gotchas).

### M0.2 · Remove production imports and credential disclosure

**M0.2a · Reduce authority in the single existing process.** Block imports,
redact all responses and logs, restrict probes and fix unsafe UI actions
immediately after M0.1a. Until the authenticated entry exists, keep
privileged API actions inaccessible to untrusted clients.
Use the [probe example](features/probes.md) to cover both unsaved and
persisted configurations. Update tests that currently accept invalid
settings until the next probe.

**M0.2b · Enforce identity at the entry and API.** Finish the policy tests
below after M0.1c. Keep the current process as the only scheduler and lock
owner throughout M0. M1.2 owns the process split and worker secrets.

- [x] Start with API tests for anonymous, viewer, operator and private metrics
  clients. Use synthetic markers to test list/detail, nested runs, errors,
  schema examples, tracebacks, browser caches and logs. Reject caller-supplied
  identity headers at direct ingress. Test session expiry, CSRF on mutations,
  restrictive origins and no direct backend bypass.
- [x] Put UI and API behind one authenticated entry. Trust identity only over
  the restricted proxy-to-app channel. Derive actor and server permissions
  there, default deny. Expose only minimal liveness and private monitoring
  separately. Remove wildcard CORS, raw database errors and unfiltered
  exception details from responses. Block restore routes in the production
  application and enforce isolation in the restore service itself, including
  direct calls. Remove import actions from Runs and Restore there. No
  production destination credentials or host network in the lab.
- [x] Strip incoming identity headers at the trusted entry, validate the
  session on every request, return 401 on expiry and clear cached data.
  For cookie sessions bind a CSRF token to the session and verify it and
  the allowed origin for unsafe requests. Test expiry during an operation.
- [x] Replace config reads with explicit safe fields and configured indicators.
  Classify sensitive fields across all schemas, mark them write-only, remove
  credential defaults and deny unclassified values in responses. Test nested
  errors as well as success. Validate create and update identically.
- [x] Restrict `POST /api/v1/plugins/{key}/test`, target tests and any other
  probe to operators and infrastructure-approved profiles. Reject arbitrary
  destinations, redirects outside the profile, socket or file overrides,
  and probes without an approved binding before any I/O. Apply the same
  restriction when saving a target. Test with a transport spy. Update probe
  clients, the plugin guide and documentation tests in that change.
- [x] Inventory every privileged plugin operation, including Vaultwarden's
  container reads. Deny those requiring unrestricted host privileges
  in the web process. Disable affected captures explicitly until M1.2
  provides a safe path. Keep the Docker socket off web deployments.
  Record affected services and gaps before any operational change.
- [x] Exercise `tests/test_api/test_{plugins,targets,restores,runs}_api.py`,
  `tests/test_services/test_restores_service.py` and the corresponding
  Jobs, Targets, Groups, Tags, Runs and Restore Vitest suites. Remove the
  hard-coded dev hostname from all four affected list pages. Remove global
  Enter-to-confirm in `ConfirmProvider.tsx`. Give Cancel initial focus for
  destructive actions.

### M0.3 · Make failures observable

- [x] Reproduce a fresh row with no file, a nine-day running job and a scan
  denied midway. Fix `services/protection.py`, `services/backups_from_disk.py`,
  `api/health.py` and `api/metrics.py`. Separate process liveness, API database
  readiness, worker heartbeat, repository identity, free space, scan freshness
  and actual readable points. A broken mount must not make the console
  unavailable. Never fall through to writing on the underlying host directory.
- [x] Bound process execution and terminate child work on deadline. A stale
  running job cannot suppress a missed schedule. Keep the original failure
  through retries. Report stale state even when an expected service emits
  no series. Maintain an external expectation list independent of discovery.
- [x] Probe in a bounded background task, never on every scrape. Persist time
  and result. Test absent, wrong, full and read-only storage separately from
  an empty repository. Exercise the protection, disk, metrics, scheduler
  execution and maintenance suites. Verify the UI shows unavailable evidence
  and a specific next action. Document alert behavior and expected heartbeat.

**M0 exit.** On synthetic data a month of failures cannot consume the last
valid generations, no secret marker reaches a reader, no production import
can start and missing storage is visible. Release these changes independently
of the v2 format. An incident response on any live installation is separate.

## M1 · From a synthetic service to an independent recovery point

### M1.1 · Contracts before infrastructure

Build M1 on the v2 development line. Keep the M0 release line separate.
Use one coordinated change for the plugin result, sidecar, discovery and
their consumers. Do not release intermediate M1 builds into production.
Use the [ownership table](README.md#developing-with-agents) to
locate decisions. Preserve M0 loss cases as behavior tests and remove
retired v1 paths from the feature examples alongside their consumers.

- [ ] Start with a failing round-trip test for one synthetic service. Use
  fixed clocks, a text record pointing to a binary file and expected bytes
  held outside the stores. In M1.1 use disposable test doubles for storage
  and validate extraction under a different root without the controller.
  Exercise real repositories in M1.3 and the standalone reader in M1.4.
- [ ] Add strict typed domain models under `backend/app/domain/` and contract
  fixtures in `backend/tests/`. Reject unknown fields, duplicate identities,
  missing required components, implicit defaults for secrets and non-UTC
  observation times. Use stable opaque IDs. Display names and tags are labels.
- [ ] Store desired plans in reviewed private infrastructure files. A plan names
  service ID, physical source, instance, owner, recipe revision, worker,
  dependencies, required components, permitted roles, schedule timezone,
  loss and recovery budgets, copy requirements and retention. The controller
  reads a validated revision. Web edits produce a proposed change for review.
  Do not offer arbitrary shell commands, endpoints or host paths in the UI.
- [ ] Define one protected manifest for one consistent cut. Include format
  version, capture ID, source and service identity, start/cut/end times,
  plan and recipe revisions, software digests, required components, relative
  member paths, sizes, digests, non-secret provenance, key-version references,
  recovery prerequisites, exclusions and verification recipe ID. Reject
  unknown formats. Never execute commands from a manifest. Bind approved
  recovery recipes to the trusted offline release.
- [ ] Persist local SQLite records with explicit versioned migrations,
  foreign-key enforcement on every connection and bounded write contention.
  Use a local single writer per store. Controller projections are rebuildable.
  Worker state is authoritative for active intents. Keep attempt and audit
  events separate from mutable projections and copy expiry. Do not share
  a SQLite file over network storage.

| Record | Identity and invariants |
| --- | --- |
| Plan revision | Service, instance and immutable revision. Record effective time and dependencies |
| Execution | Stable occurrence ID per service, instance and due instant, or manual idempotency key. Bind one revision on claim |
| Attempt | Execution ID plus attempt ordinal. Persist worker, fencing epoch, deadline, state and redacted error code |
| Capture | One ID per physical cut, manifest digest and component set. Never combine retries from different cuts |
| Copy receipt | Capture ID, repository ID and actual snapshot ID, observed manifest digest, storage domain, commit, read and expiration times |
| Drill receipt | Capture, actual copy, recipe and runtime IDs, check results, duration, cleanup and verification timestamps |
| Hold and deletion intent | Exact point, store, owner, reason, policy revision, audit trail and terminal result |

- [ ] Change the v2 plugin result in `core/plugins/base.py` to require the
  helper-published `artifact_path`, UTC `cut_time` and consistency method.
  The recipe obtains the cut from a confirmed snapshot or a recorded writer
  barrier. Reject unknown or out-of-interval cuts. Record publication, copy
  and observation separately. Never infer the cut from the sidecar timestamp.
- [ ] Replace the absolute path in the v2 sidecar with a canonical relative
  member path, size, SHA-256, capture ID and source ID. The absolute path
  returned by the helper is local to staging. Update `core/plugins/sidecar.py`
  and `artifacts.py` so both publisher and reader validate against a caller-
  owned root, the protected manifest and actual bytes. Test a new mount
  prefix, renamed member, symlink escape and substituted sidecar. Never
  weaken the existing publisher's identity checks or accept an old format.
- [ ] Retire v1 routes, unported plugin packages and dependent scheduler,
  client and UI code from the v2 build in this same change. Start with
  the fixture and qualified recipes only. Expose the read-only v2 recipe
  list and schema from M3.2 here. Provide a minimal read-only frontend
  for those routes. No old-format reader or API aliases.
- [ ] Update AGENTS.md, ADDING_PLUGINS.md, `tests/test_documentation_contract.py`,
  discovery tests, frontend mocks and client tests in M1.1. Replace tests
  tied to retired interfaces with v2 assertions for retained behavior.
  Carry forward safety, negative and isolation cases. Keep evidence for
  unported plugins in the existing versioned plans and Git history. Verify
  that discovery excludes them, removed routes are absent and no backend
  or frontend code imports retired modules. M1 must pass its repository
  checks without depending on M3.

### M1.2 · Durable work and host ownership

- [ ] Isolate worker tests with pytest `tmp_path` and a unique project name
  per Compose lab. Check the fixture marker and expected store identity
  before source access. Refuse unknown destinations or live credentials.
  Tear down only resources owned by the test.

- [ ] Move schedule evaluation into the designated host worker. Persist the
  last authorized plan locally. A disconnected worker keeps its assigned
  schedules while the console is down. Only one worker owns each physical
  source. No automatic takeover of an unreachable host. Transfer ownership
  only after fencing the previous executor and reconciling its intents.
- [ ] Use the same execution function for manual and scheduled requests.
  Serialize overlapping physical resources including aliases. Atomically
  claim an occurrence, refresh a bounded lease and check the fencing epoch
  before source operations and publication. Expired claims become uncertain.
  Confirm child termination, source lifecycle and repository outcome before
  retrying. Never replay an ambiguous external export blindly.
- [ ] Persist work transitions from queued to claimed, capturing, staged,
  committing and terminal. Retry transient errors with bounded backoff
  within the remaining budget. Explicitly classify invalid configuration,
  incompatibility, interrupted, skipped, overdue and ambiguous outcomes.
  After downtime record missed occurrences and run one current catch-up.
  A plan change at the due time cannot double-dispatch.
- [ ] Worker-initiated authenticated transport carries typed requests and
  deduplicated receipts. Authorize per worker and source. Persist outgoing
  receipts until acknowledged. Test partition, reordered events, duplicate
  requests, stale leases, process death and clock skew with fake clocks.
  Keep the controller, worker and offline reader in one codebase.
- [ ] Only after claim, fencing and transport tests pass, split the web
  and worker processes. Implement worker-owned rescheduling, manual requests,
  resource locks and connectivity checks. Add the operator-only v2 probe
  from M3.2 by approved service ID and revision. Verify that web startup
  never starts a scheduler. Test two web instances
  and one partitioned worker against a single due occurrence.
- [ ] Give only the worker access to approved secret references. Provision
  new definitions outside the app. Treat earlier database copies as sensitive
  and address rotation separately. Never export plaintext to recreate plans.
- [ ] Where needed, use a host-local helper limited to named sources, fixed
  operations and bounded duration. Journal initial state before intervention.
  Resume only what the helper stopped, independently of worker survival.
  Test death, reboot, pre-stopped sources and ambiguous ownership. Keep
  unsupported container reads blocked. Never provide a generic exec proxy.

### M1.3 · Repository pilot

- [ ] Bind the plugin's `/backups` to private encrypted scratch with verified
  identity, restrictive permissions, quota and cleanup deadlines. Use
  `create_backup_artifact()` or `write_backup_bytes()` for a nonempty artifact
  and required sidecar. Treat the pair as staged only. Validate both before
  packaging the protected manifest, artifact and sidecar in one snapshot.
  Never mark a partial upload successful or expose plaintext staging to the UI.
- [ ] Implement a thin restic adapter under `backend/app/services/` for commit,
  enumerate, read, copy, verify and expire. Pin a tested binary and record
  its version. Bound child lifetime and output, redact diagnostics and keep
  credentials out of argv. Begin with two disposable repositories. Test
  denied deletes using a real permission boundary before assuming append-only
  behavior. Benchmark capture throughput, scratch peaks, restore speed,
  compressed dump growth and projected retention cost.
- [ ] Separate repositories, keys and copier permissions by trust domain.
  Pin allowed repository-to-source bindings in the kit. A lower-trust
  writer cannot supply billing data even with a plausible manifest. Reject
  cross-domain claims during both copy and catalog rebuild. Test an abrupt
  exit holding a repository lock with the actual storage permissions.
  Demonstrate bounded recovery of a proven stale lock under separate
  maintenance authority while live operations and data remain protected.
  Reject storage that requires granting writers general delete rights.
- [ ] A capture worker may append to its scoped repository. A separate copier
  reads the local snapshot and writes a separately keyed, independently
  administered offsite repository. No shared deletion authority. Resolve
  the destination's actual snapshot ID by reading its protected manifest.
  A successful command, matching timestamp or tag is insufficient.
  Reconcile ambiguous commits by capture ID and digest before reissuing.
  Quarantine conflicts. Verify old points remain retrievable after a source
  identity is lost. Store protection against administrative deletion or
  an offline generation outside the worker's trust domain.
- [ ] Apply the M0 retention rules per repository using immutable snapshot
  IDs. Only a separate maintenance identity can forget snapshots or compact
  data. Recompute holds and deadlines at execution, coordinate with readers
  and the copier, keep independent generations even if the local point
  disappears. Do not mirror deletes. Fail safe on lifecycle-policy conflicts,
  incomplete listings or unexpected generation churn. Test capacity alarms.
- [ ] Record distinct states for local publication, independent copy,
  successful data read, validated extraction and isolated application proof.
  An external verifier verifies bytes and records its own observation.
  Default metadata checks cannot assert a full data read. Rotate through
  data subsets and record the last complete sweep.

Use the following failure tests to decide whether the pilot can proceed.

| Fault injected | Required observation |
| --- | --- |
| Capture identity compromised | It cannot delete an old snapshot or reach the independent store. Separate repositories prevent access across unrelated trust domains |
| Junk captures flood the newest dates | A previously proven point survives maintenance. Capacity risk is visible even when the controller is unavailable |
| Copier interrupted after remote commit | Reconciliation finds that exact snapshot, rereads its manifest and issues one receipt without recapturing the source |
| Correct metadata with unreadable data | Metadata and full-read results disagree visibly. No extraction proof or application proof is issued |
| Missing controller after an operator hold | Retention stays suspended for affected data until the separate hold record is recovered and reconciled |
| Emergency recovery after key rotation | The kit can still open an older retained generation and the latest one, with no live vault access |

Keep the authoritative hold journal outside disposable projections under
maintenance custody. On loss of a journal or an incomplete inventory,
rebuild read-only first. Record the independent store's actual protection
window, reserve for interrupted compaction and tested cost per retained
generation. If the selected storage cannot satisfy the permissions or
survive the loss exercise, reject the combination before introducing work
data. Keep the same tests for the next storage candidate.

### M1.4 · Offline recovery before the first application

- [ ] Implement one pure selection function over scope, incident time,
  evaluation time, excluded domains and observed copies. Return one of
  three typed outcomes. `Eligible` identifies the newest usable point.
  `Blocked` explains why no point can be used, such as a known lost key.
  `Unknown` identifies missing evidence when eligibility cannot be decided,
  such as key availability that nobody has checked. Test through the
  offline reader with the controller absent. Preserve these outcomes in
  the M3 API, console and alerts.
- [ ] Package a standalone reader with trusted executables, recipe catalog,
  a self-contained runtime, pinned restic binary, operator instructions
  and separately held access references. Keep independently retrievable
  offline OCI archives of the exact service images. Verify digests against
  the trusted kit and import into an empty local cache with pulls disabled.
  No dependency on controller login, online package downloads,
  service DNS, Git, vault or local repository. The emergency kit needs its
  own independent custody and versioned updates after rotations.
- [ ] Rebuild an empty catalog by inspecting authenticated manifests.
  Recover source identity from the manifest, never from the destination.
  Revalidate paths, sizes, digests, required versions and available key
  references before staging. Reject traversal, links, special files, archive
  expansion beyond limits and tampered or mixed components. Extract to a
  new private directory only. Reconstruct any required artifact layout
  inside private staging. Never trust stored absolute paths.
- [ ] Exercise a fixture through the v2 plugin contract, controller
  loss, independent copy retrieval, rebuild and file extraction with
  external networking disabled. Use only internal lab links between services.
  Inject crashes after staging, after commit and before receipt
  acknowledgement. Verify no duplicate publication, false success
  or premature deletion. Confirm unknown audit or proof history stays
  unknown after a rebuild. Test absent keys and silent truncation.

**M1 exit.** Record the two repository IDs, distinct capture and receipt IDs,
redacted timings, scratch budget, tested access restrictions and offline
recovery result for synthetic fixtures. No real service needs to be stopped
to reach this point.

Implementation references include [restic copy and checks](https://restic.readthedocs.io/en/stable/045_working_with_repos.html),
[append-only retention considerations](https://restic.readthedocs.io/en/stable/060_forget.html)
and [Docker daemon security](https://docs.docker.com/engine/security/).
