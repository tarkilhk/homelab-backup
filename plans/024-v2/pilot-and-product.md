# M2 and M3 · Recover billing, then build the console around it

[Plan 024](README.md) · All items TODO. M2 requires M1's offline reader.
Use only synthetic source data, disposable local destinations and fixed lab
identities. All examples describe proposed behavior.

## M2 · Invoice Ninja

### M2.1 · Establish a viable cut before implementing the recipe

- [ ] Reconcile the exact image, architecture, storage driver, writers, key
  dependencies and app paths with the current infrastructure declaration.
  Literal Compose tags at the planning revision are Invoice Ninja 5.14.1,
  MySQL 8.4.13.1 and nginx 1.31.11. These are unverified declarations.
  Resolve each tag and check the running lab version before relying on it.
  Distinguish database server, dump client and the separately pinned MySQL
  Shell 8.4.0. If a tool pin changes, align `backend/Dockerfile`,
  `backend/tests/test_repository_hygiene.py` and the existing CI image checks.
  Pin actual lab manifests, preserve the matching offline images and record
  upstream support for this topology. Reject unsupported remote object stores
  rather than silently omitting their data.
- [ ] Keep the [native export findings](../016-invoice-ninja-current-contract.md)
  as evidence of a partial workflow. A queued import does not prove restored
  attachments. Design a new composite recipe with its own explicit contract.
  No fallback to native export on a failed database capture.
- [ ] [Plan 019](../019-mysql-8-4-shell.md) demonstrated a zero exit status
  despite a consistency warning. Do not resume that generic Shell design,
  broaden grants or assume an online dump synchronizes files. In a disposable
  lab, first prove a bounded period with all application writers drained,
  including cron, queue workers, web requests and other database writers.
  Block schema changes. Validate transactional table engines, objects,
  privileges, GTID settings and dump options against the
  [MySQL manual](https://dev.mysql.com/doc/refman/8.4/en/mysqldump.html).
- [ ] First prototype a whole dump and final file delta while writes are
  stopped. Pre-copy files if needed. Reconcile deletions and content changes
  during the final pass. Use storage snapshots to shorten pauses only if the
  common cut is demonstrated. Collect actual pause, dump and resume timings.
  Publish nothing on unconfirmed drain, ambiguous consistency or failed
  resume. If the lab cannot prove this within the agreed disruption budget,
  keep billing blocked and report which constraint failed. No production
  downtime or additional privilege is assumed.
- [ ] Treat the pause as a consistency reference only. Compare it with
  establishing a database snapshot and an immutable file snapshot while
  writers are drained, then resuming before streaming the bulk data.
  Require an observable database snapshot boundary before release. A file
  snapshot alone cannot establish it. Inject paired updates on both sides
  of release and reject any split revision. Measure maximum pause per run
  and total interruption per day. Without a viable non-disruptive method
  or explicit tolerance, leave live scheduling blocked. A slower interval
  requires recording the actual larger loss window.

### M2.2 · Implement the composite and restore together

- [ ] The 0.4.4 [generic drill](../../backend/scripts/plugin_drill.py) makes
  two backups but restores only the last one. In v2 independently verify
  both captures against original fixture bytes and totals held outside
  both repositories. Bind one receipt to each fresh destination and restored
  capture. Fail the combined result if the first restore is skipped, even
  when the second succeeds. Exercise this failure cheaply with fixtures
  before the designated exact-image invocation.
- [ ] Write a service-specific execution sheet per [the plugin contract](../../ADDING_PLUGINS.md)
  covering source evidence, exact pins, schema, failure mapping and the
  intended isolated restore. Start with one failing public test in
  `backend/tests/plugins/test_invoiceninja_composite.py`. Add the new plugin
  under `backend/app/plugins/invoiceninja_composite/`. Use the flat schema,
  discovery, connectivity, status and publication helpers. Reuse measured
  database and file logic. Extract shared code only when a second recipe
  needs it.
- [ ] Capture the application database, private storage, unique public assets
  and a file inventory in one helper-published bundle. Record deployment
  revision, matching application key reference and image digests in the
  protected manifest. Secret values remain outside it. Exercise missing
  files, empty-but-required directories, upload races, wrong key generation,
  renamed hosts, partial dumps and restore with a changed working directory.
- [ ] Restore to an empty private database and fresh volumes only. Stage the
  exact runtime and key using the isolated kit. Disable schedulers, billing,
  notifications, email and webhooks. Block egress, production networks and
  live credentials. Verify source and destination identities differ before
  any mutation. Never import executable work from an untrusted manifest.
- [ ] Create a synthetic client, invoice, currency, total and attachment with
  an independent expected hash. Capture A, change the total and document,
  capture B. Destroy source access and local repository access. Retrieve
  A and B separately from the independent store into fresh isolated instances.
  Prove application reads, original file bytes, correct revision and restart
  persistence. Verify an extraction-only path for one file. Iterate the
  two complete rounds in one designated drill invocation per the guide.
- [ ] Negative proof must reject a valid database paired with another cut's
  documents, unavailable key, wrong image, missing dependent copy and
  destination network access. Failure must leave the original copy untouched
  and clean up scratch. Record partial outcomes explicitly. Claim automatic
  recovery only for the scope actually demonstrated.

**M2 exit.** Record time to first file, first useful app and restart, maximum
pause and loss-window margin. Aim for one file in ten minutes and useful
billing in four hours. A successful point with missed timing is recoverable
but outside the objective. Use this measurement to size real storage and
networking. Local lab evidence cannot authorize production cutover.

## M3 · One recovery planner for CLI, UI and alerts

### M3.1 · Compute the answer before drawing it

- [ ] Extend M1.4's [selection contract](foundation.md#m14--offline-recovery-before-the-first-application).
  Take service, incident and evaluation times, unavailable failure domains,
  required scope and known observations. Exclude future
  points, failed domains, expired copies, missing prerequisites, incompatible
  releases and incomplete sets. Require a single consistent cut per service.
  Show reasons for rejected points. Return the newest eligible candidate,
  latest actually drilled point, age at incident, estimated retrieval time
  from measured throughput and unresolved dependencies. A newer undrilled
  point must never inherit an older drill result.
- [ ] Share the [11:00 incident fixture](#incident-fixture) with the
  offline reader. Test host loss, NAS loss, missing keys and unknown
  availability separately. Reconstruct a missing catalog. Use incident
  time for the cut and evaluation time for actual availability. A late
  publication cannot retroactively improve compliance. Reject cuts after
  the incident even when they have a newer receipt.
- [ ] Determine recovery order from required dependencies. Detect cycles
  and identify the offline step that breaks each one. Show the bottleneck
  and confidence of estimates, and separate data loss from elapsed restore
  time. Avoid a composite health percentage.

#### Incident fixture

Set the incident at 11:00 with a one-hour loss limit. Seed a complete
10:30 NAS point, a 10:00 database-only independent copy and a complete
09:30 independent point. Use the same time zone on every surface. Compare
point identity, scope, skipped reasons and budget.

| Change one fact | Expected result |
| --- | --- |
| Lose only the application host | 10:30, 30 minutes of work at risk |
| Also lose the NAS | 09:30, 90 minutes at risk. The 10:00 database lacks documents |
| Also lose access to the independent key | No eligible point. Identify the missing prerequisite |
| Replace the confirmed key loss with missing key evidence | Unknown eligibility. Show what must be checked before relying on this point |
| In a separate case a surviving 10:56 cut publishes at 11:05 | At 11:06 the point may be recovered. At 11:00 it was unavailable |

Open the incident from Overview, billing detail and Recovery. Reload the
selected incident and compare the exported plan with the offline result.
Add a feature page once the lab or browser journey is runnable.

### M3.2 · Interfaces

This table describes the complete console API. M1.1 delivers recipe discovery
and schemas. M1.2 delivers worker probes. In M3, consume those endpoints,
add the remaining routes and test the full operator workflow.

| Proposed interface | Contract |
| --- | --- |
| GET /api/v2/overview | Redacted incidents ranked by work priority, loss budget, evidence time, owning instance and next action |
| GET /api/v2/services and /services/{id} | Desired plan, dependencies, observed copies, exclusions and next expected events. No raw plugin config |
| GET /api/v2/recipes and /recipes/{id}/schema | Allowed recipes and typed fields, conditional display rules and non-sensitive reference slots |
| POST /api/v2/proposals | Validate a draft against its base revision and export a redacted change. No activation or secret values |
| GET /api/v2/services/{id}/holds | Redacted hold status from maintenance custody. Hold changes stay outside the web app |
| GET /api/v2/activity | Cursor pages by service, occurrence, operation and status. Immutable historical membership and grouped retries |
| POST /api/v2/recovery-plans | Side-effect-free incident projection. Return the candidate, proof, blocked points and ordered prerequisites |
| POST /api/v2/probes | Operator only. Worker tests an approved service ID and plan revision. No custom configuration |
| POST /api/v2/captures | Operator only. Idempotency key, service and plan revision. Return 202 and operation ID. Reject unavailable ownership |
| POST /api/v2/policy-previews | Evaluate affected scopes, expected runs and retained dates on synthetic or observed history. No direct deletion |
| GET /api/v2/drills/{id} | Lab-produced redacted receipt and progress, with separate cleanup status |

- [ ] Define typed responses with observation times and structured error
  codes. Use one event projection for API and Prometheus. The private lab
  owns recovery execution. Production can create a plan, never supply a
  destination, start an import or run a shell. The offline CLI supports
  inventory rebuild, plan, private extraction and lab verification.
- [ ] Expand the M1 read-only frontend into the service console. Use one
  direct service schedule and labels for filtering. Separate browser
  preferences from global policies. Test conditional forms against the
  published schema and exercise the worker probe with a permitted service
  and a rejected override. Only private configuration changes activate a
  policy.

### M3.3 · User journeys

| View | What an operator can do | Testable result |
| --- | --- | --- |
| Overview | See critical gaps, independent copy lag, worker loss and capacity warnings with direct links | Identify the work service with greatest potential loss in under 30 seconds |
| Services | Inspect required data, exclusions, latest points, version changes and proof. Draft a schedule or recipe | Typed choices, conditional fields, required values, write-only references and next three local run times. No hidden auto-tags |
| Recovery | Choose lost component, incident time and scope. Compare points and download a safe plan | Reproduce the 11:00 fixture on mobile and desktop without a production destination selector |
| Activity | Follow a job across retries, partial failures, maintenance and cleanup | Live updates for active jobs. Find the 21st event and a restore after its originating schedule was removed |
| Policies | Compare retention and scheduling changes, including extended outage and holds | Preview and applied plan agree or stale changes are rejected. Display impacted work services and projected capacity |

- [ ] Build the billing detail and recovery view first, then overview,
  activity and policies. Keep React, TypeScript and TanStack Query.
  Use one planner for service detail, recovery and activity. Derive fixture
  states from the API contract and show unknown evidence explicitly.
- [ ] Prove keyboard and screen-reader navigation, small screens, stale and
  empty states, role restrictions, slow or disconnected workers, clock
  display and refresh during an active operation. Use Vitest and MSW for
  deterministic state tests. Pin Playwright and Chromium in the frontend
  toolchain, add a dedicated browser script and use synthetic responses
  with external requests blocked for isolated journeys. Drive the same
  [NAS-loss case](#incident-fixture) through the browser against a real
  local API seeded with synthetic observations. Compare it with both the
  offline output and the independently specified expected point and reason.
  Record where browser coverage ends and lab evidence starts.

### M3.4 · Build and test the incident workflow

1. **Navigation and state.** Replace the routes in `frontend/src/routes.tsx`
   and navigation in `layouts/AppShell.tsx` with the five views above.
   A service, incident time, lost location and activity filter survive
   reload and Back. Use opaque IDs in URLs. Never put secrets or original
   filenames there. Clear cached data on logout or identity change.
2. **Service detail.** Start with billing. Place the answer and next action
   first, followed by required components, copy timeline, drill evidence and
   exclusions. Use separate text labels for copied, read and application
   tested. Provide a list equivalent to the timeline. Link each rejected
   point to its exact reason. Keep the selected incident time fixed during
   refresh and flag changed availability before exporting a plan.
3. **Overview and alerts.** Each row names the service, risk, last usable
   cut, time left or overdue, observation age and next action. For the NAS
   scenario the lead reads “Billing · 09:30 is the latest usable copy ·
   30 min over budget”. Let the operator open “Compare recovery points”.
   An absent worker remains visible even with zero recent events. Move
   historical trends below active risks. Remove plugin counts and generic
   success charts. On a narrow screen keep risk and action together.
4. **Activity and policy.** Link alerts to a filtered attempt history.
   Report “capture succeeded, copy failed” with both timestamps. Preview a
   schedule in the service timezone, including date boundaries, and compare
   the dates that survive a policy change. Export a redacted proposal for
   the private configuration workflow. Mark it active only on observing the
   matching revision. No browser write access to Git or repository storage.

Test the M3.1 incident scenarios at desktop and phone widths with
the same fixture clock and timezone. Time a person unfamiliar with the
screen from opening Overview to identifying the at-risk service, best
usable point and reason. Record misclicks and lost context. Automate the
expected answers and focus order separately from that usability measurement.

**M3 exit.** A user can find the affected work service, explain why a newer
point is excluded and obtain the same recovery plan offline. No destructive
action can be completed by pressing Enter on a newly opened dialog.
