# Plan 024 · Homelab Backup v2

**IN PROGRESS · P0 · XL · high risk** · Planning baseline 2026-12-29, application
`eea3d13` (0.4.4), infrastructure `f9348c08`. M0
is active. This plan proposes a clean break. It grants no access, downtime,
deployment or production restore authority.

## What we are building

Keep Proxmox responsible for machines. Homelab Backup should recover one file,
one service or a dependency-ordered set of services without rolling back an
entire guest. Give work data the shortest loss windows. Restore only in an
isolated local lab. Deliver verified files and a human-readable recovery plan.
The product has no production import or traffic cutover operation.

**First decisive demonstration.** On a clean lab machine with no primary NAS,
controller database, Git server, live vault or production DNS, use an independent
copy and separately held recovery kit. Find the last complete Invoice Ninja
point before a simulated incident. Extract one attached document, then boot
a fresh instance. Read the invoice and compare its total and original document
bytes before and after restart. Remove the attachment and prove the same
workflow refuses to report success.

## Start here

For the next change, open [M0.1a in the safety plan](foundation.md) and
the [retention example](features/retention.md). Start with the sole old
copy. The example distinguishes the current passing test from the behavior
we need. There is no prerequisite tooling milestone.

For other changes, find the [operator behavior](features/README.md), use
the [v2 glossary](../../CONTEXT.md) for unfamiliar terms and consult
[module ownership and verification](#developing-with-agents) when a change
crosses modules or needs a new way to prove its effect. These references
are for development. The private service register tracks actual coverage.

## Delivery plans

1. [Safety and execution architecture](foundation.md) covers M0 and M1.
2. [Billing pilot and product design](pilot-and-product.md) covers M2 and M3.
3. [Service waves, drills and rollout](rollout.md) covers M4 through M7 and the operational handoff for each service.

The milestone IDs give execution order. Begin with M0.1a, M0.2a, M0.1b,
M0.1c, M0.2b and M0.3, in that order. Within each milestone, use the
numbered work items as reviewable changes, each with its own failing test,
implementation and observable result. Keep one milestone active, record
evidence here and pause before starting the next as required by
[AGENTS.md](../../AGENTS.md). Production promotion is separate from local proof.
A blocked source stays visible while independent work within the milestone proceeds.

| Milestone | Depends on | Main outcome | Evidence for completion |
| --- | --- | --- | --- |
| M0 · Prevent loss | Current code | Independently releasable safety repairs | Outage simulation preserves readable points, credentials stay out of responses, production imports are impossible |
| M1 · Recover without the controller | M0 | Durable execution, portable manifests, encrypted repositories and offline reader | Fixture survives controller and local repository loss, including interrupted publication |
| M2 · Billing pilot | M1 | Complete Invoice Ninja recovery in a private lab | Two independent captures and fresh restores, plus a negative attachment test |
| M3 · Console | M2 | Work-first overview, services, activity, recovery and policies | Operator completes the M3.1 incident scenarios using the same planner as the CLI |
| M4 · Work and foundations | M3 | Reuse recipes across business services and their prerequisites | Each work scope has a tested path or named unresolved risk. Never mark a blocked scope protected |
| M5 · Recurring proof | M4 inventory and working lab | Automatic scheduled local drills and independent failure reporting | Stale proofs, silent workers and failed canaries appear even with controller down |
| M6 · Detect drift | M5 | Reconcile desired protection against infrastructure changes | New volume, removed service and unsupported upgrade produce actionable diffs |
| M7 · Complete coverage | M6 | Personal data, rebuild plans and site-loss exercise | All scopes accounted for, measured recovery order and remaining gaps published |

M0 can ship first. M1–M3 are a local end-to-end release candidate. M4 is the
first work rollout wave. Automate recurring drills in M5 only after the same
procedures work manually. Do the isolated drill when adding each capability,
starting in M1. Do not wait for M5 to test recovery.

## Developing with agents

These are decisions to keep together. Start with ordinary functions in
existing files. No package, class, process or interface per row is required.

| Question | Decision owner | Observable result |
| --- | --- | --- |
| Which copies may expire? | Retention | Preview and cleanup agree, surviving bytes and history match expectations |
| Which service is overdue? | Protection | Alerts and UI report the same missing evidence |
| What shares a cut? | Capture recipe | Mixed documents and database are rejected |
| Who may act? | Execution | One source owner after a retry or interruption |
| Which copy exists? | Repository | A lost acknowledgement reconciles to the same snapshot |
| What can I recover? | Recovery | Console and offline reader agree given identical observations |
| Did it work? | Drill | An independently expected record and attachment survive restart |

Keep policy out of routes, React views and CLI commands. Pass explicit
times and observations to decisions. Validate outside inputs at entry
and enforce permissions where effects occur. Keep the production API
free of lab import authority. Add an adapter when a real second implementation
or permission boundary calls for one.

Use pytest and Vitest directly in M0 and M1. Start with one failing case
at the public interface. Check actual effects and any affected consumers.
Update the [feature map](features/README.md) when a runnable path changes.
Record results and remaining gaps in the [execution record](#execution-record).

If the M2 lab or M3 browser setup proves repetitive, capture the tested
steps in `.agents/skills/verify-homelab-backup/SKILL.md` and link it from
AGENTS.md. Reuse the map and plugin guide. No additional runner or CI gate.

This approach draws on [Poteto's feature map](https://github.com/poteto/verification-skill-example),
[pstack's architecture guidance](https://github.com/cursor/plugins/blob/main/pstack/skills/architect/SKILL.md)
and [Matt Pocock's engineering skills](https://github.com/mattpocock/skills).

## Proposed objectives

RPO means maximum time between the incident and the source cut of a usable
point. RTO means elapsed time from incident declaration to a useful service,
including access, prerequisites, retrieval, boot and content checks. Measure
with replacement compute available. Measure full site loss separately.

| Service class | Starting loss limit | Starting recovery time | Policy |
| --- | --- | --- | --- |
| Billing, appointments, working notes, primary Git | 1 h | 4 h | Independent copy within the same budget |
| Other work and unique working files | 4 h | 8 h | Same independent-copy requirement |
| Bootstrapping, credentials, shared data stores | 4 h and on material change | 2 h | Inherit any tighter dependent requirement |
| Irreplaceable personal data | 24 h | 48 h | Promote business records to work policy |
| Convenience | 7 days | 7 days | Rebuild if demonstrably reproducible |
| Disposable | Rebuild | As needed | Declarative recipe and test, no fabricated backup |

These are hypotheses. Run a non-disruptive synthetic fixture every 30 minutes,
allow 10 minutes to capture and publish, 15 to copy and verify, and 5 for
jitter. That leaves no full retry budget. Alert on loss of margin before
breach. If measured throughput, downtime or contention cannot satisfy this,
change the mechanism or expose the unmet objective. For stopped services use
the last meaningful change and a verified stopped-state observation. Do not
manufacture fresh timestamps. A full writer pause every 30 minutes would
interrupt billing 48 times a day. Use a stopped-writer capture only as the
lab reference for consistency. No live cadence follows from that experiment.
M2 tests alternatives and keeps any unmet objective visible.

The planning inventory contains 192 Compose declarations across 16 entrypoints,
grouped with host-managed dependencies into 56 scopes. Twenty are work, twelve
foundations, twelve personal, eight convenience and four rebuild. Live instance
counts may differ. Keep deployment paths, machine names, secret mappings
and actual service ownership in the private infrastructure
repository. Ship synthetic examples in this repository.

## Decisions and responsibilities

| Decision | Proposed implementation | When it matters |
| --- | --- | --- |
| Application team | Keep Python, FastAPI, SQLite on local storage, React, TanStack Query, existing drill knowledge and atomic artifact helpers. Replace target/tag scheduling with explicit service plans | M0–M3 |
| Infrastructure owner | Provision host-specific identities, private ingress, encrypted scratch, independent storage, constrained helpers and alert routing in infrastructure code | Before the relevant live rollout |
| Operator custody | Hold emergency access separately from live dependencies. Determine real downtime tolerances, offsite cost/location and custody of restricted keys | Before any affected live operation, synthetic inputs until then |
| Repository format | Pilot restic. Validate copy, retrieval, access separation, recovery time and lifecycle before committing to the backend for work data | M1 |
| Compatibility | New service IDs, API, data store and format. No implicit migrations, dual readers, aliases, write-through or old schedule import | M1 onward |

Existing plans are evidence for specific versions and previous constraints.
[Plan 001](../001-service-backup-plugin-roadmap.md) and
[Plan 007](../007-coverage-ledger.md) remain historical inputs. Plan 024 adds
repository orchestration and verification to the product. Infrastructure
still provisions and administers the storage. [Plan 023](../023-production-verification-rollout.md)
describes earlier rollout work and does not authorize v2 actions. Proposed
interim policy is to leave existing production schedules under their current
owners and defer new Plan 023 promotions during the rebuild. Keep local-only
services explicitly unverified. If a work gap needs earlier action, handle
that scope under Plan 023 separately and reconcile ownership before M4.
Do not count Proxmox coverage as application proof.

## Design review · 2026-12-29

Neon's independent review identified four blocking issues in the first
draft. These are the decisions and the tests that should keep them closed.

| Issue | Decision | Regression case |
| --- | --- | --- |
| Successful runs could displace the sole readable file | M0.1 verifies bytes and archives referenced records before allowing expiry | Among three reported successes, the latest two are unreadable. No file or history disappears |
| Web and worker could both own an operation | Keep M0 in one process. Complete durable ownership and fencing before the M1.2 split | Partition the worker and start two web processes. Only the owner acts |
| An absolute sidecar path binds recovery to the original host | Use relative member identity inside the v2 bundle, validated under the reader's own root | Retrieve into a different mount. Accept identical members and reject a substituted file |
| Publication time can obscure lost work and a frequent full pause can disrupt billing | Record the proven source cut and measure disruption separately from freshness | Distinguish the 10:56 cut from an 11:05 publication. Prove each side of a concurrent invoice update remains consistent |

Other changes cover independent permissions, abandoned repository locks,
offline image archives, browser tests, form and proposal APIs, release
checks and the interim rollout policy. The unusual image tags were verified
against the infrastructure declaration only. Actual image qualification is
implementation work.

The follow-up review closed the original blockers and found two sequencing
gaps. M0.1a now changes the tests when deletion is first disabled. M1.1
changes the plugin result and portable sidecar together, retires the old
interfaces and updates their consumers and contract tests. The full console
can then build on those contracts in M3.

Neon’s review of the agent guidance found M0.1a small enough to ship.
The follow-up edits keep only runnable examples in the map and move
recovery decisions into the product milestones. The temporary deletion
suspension trades storage capacity for protection until M0.1c.

## Execution record

[Implementation results and commands](evidence.md)

**Planning baseline · eea3d13.** The commands in the [retention](features/retention.md)
and [probe](features/probes.md) pages passed six backend and two frontend
tests. They characterize current behavior. No new capability was exercised.

For each implementation milestone, append the fixed source and infrastructure
revisions, work items completed, exact commands and outcomes, measured timings,
review findings, unresolved risks and the next work item. Keep local, deployed,
copied and restore-tested evidence distinct. Use no private payloads or secrets.

Follow the repository verification ladder. During editing run the smallest
test at the public seam. Once stable run the affected suite, then one
Standards/Spec review and repair pass. Repeat review only for a new P0/P1.
Run the expensive exact-image drill once when applicable. For plugin work
that invocation must exercise the two consecutive independent rounds required
by [ADDING_PLUGINS.md](../../ADDING_PLUGINS.md). If it fails twice, diagnose
with a targeted reproducer. Run the full gates once after the applicable
steps pass. Reuse fresh evidence.

Run the full implementation gates from the repository root.

```sh
backend/.venv/bin/python backend/scripts/check_version.py
(cd backend && .venv/bin/pytest -q && .venv/bin/mypy app && .venv/bin/black --check app tests && .venv/bin/isort --check-only app tests)
(cd frontend && npm run lint && npm test -- --run && npm run build)
```

Follow [CONTRIBUTING.md](../../CONTRIBUTING.md) for release version alignment,
publication and tags. No version bump for planning. First executable item is M0.1a.
