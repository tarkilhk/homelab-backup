# M4 through M7 · Work coverage, proof, infrastructure changes and rollout

[Plan 024](README.md) · All items TODO. Local drill results and real deployment
evidence have separate states. Never run a production restore.

## M4 · Work first

Seed a private register from the assessed infrastructure revision. Assign each
instance an owner, priority, authoritative components, exclusions, dependency
IDs, host, recipe, storage domains, key custody, loss and recovery objectives,
latest proof and blocker. A group can own several independent instances.
Prevent test evidence crossing identities. Prepare one service-specific
implementation plan before each new plugin, using [ADDING_PLUGINS.md](../../ADDING_PLUGINS.md).
Recheck exact versions and authority each time.

Reuse the [feature map](features/README.md) across services. Add a new
page only for a distinct operator path or fixture requirement. For each
new recipe, put the service-specific content assertion in its executable
drill. Reuse that assertion in M5. A synthetic run can demonstrate the
driver works but cannot refresh the proof date of a real copy.

| Wave | Service and dependency scope | Capture strategy and minimum isolated proof |
| --- | --- | --- |
| M4.1 | Emergency kit, network, firewall, DNS, registrar, NAS and Proxmox control state | Separately held bootstrap addresses, encrypted configuration exports, storage layout, ACLs and known images. Resolve a private test name and reconstruct a sandbox share without live DNS. No duplicate guest backup engine |
| M4.2 | OpenBao, Revaulter, vaults, OneCLI, agent delegation | Raft snapshot with operator-held unseal procedure. Relay database, original identity and enrollment together outside Bao. Vault data and keys with independent emergency access. Recover a canary after restart. Prove revoked grants stay invalid. Respect existing CA custody restrictions |
| M4.3 | Shared PostgreSQL, backup controllers and Portainer | Inventory databases, grants, extensions and owners. Recover marker data and permissions. Test point-in-time recovery where objectives require it. Rebuild both catalogs without starting jobs. Recreate a benign isolated stack |
| M4.4 | Billing and Cal.com | Apply M2, then requalify the database recipe against PG18 and the actual Cal.com version. Verify booking and event type after restart with integrations disabled. Reuse [018](../018-calcom-6-2-postgresql.md) as PG16 evidence only |
| M4.5 | Primary and NAS Gitea, registry and company website | Qualify current images separately. Coordinate database, repositories, LFS, packages, release assets and key material. Clone, read a private issue, retrieve a package by digest and serve a site offline. Preserve an independent Git bundle and essential images for bootstrap |
| M4.6 | Standard Notes, Paperless, Monica and Speakr | DB plus uploads or complete native export. Check note decryption and linked file, document search and original hash, CRM activity and attachment, meeting transcript and recording. Keep [004](../004-standard-notes-composite.md) and [006](../006-paperless-native-export.md) downtime and authority issues explicit |
| M4.7 | Metabase, Hindsight, Hermes, dev, Quartz and client file transfers | Restore dashboard against fixture data, read a memory, recover unpushed changes and attachments, rebuild authored pages and verify a client file plus access rules. Disable external actions |
| M4.8 | Airbyte and GenBI warehouse, orchestration, governance and notebooks | Preserve unique objects and matching catalog versions, checkpoints, deployments, governance records and user work. Prove a historical table read and offline notebook execution. Do not start stopped stacks for inventory |

Separate identity recovery from readiness of every convenience gateway. Use
offline materials to break dependency loops. The first lab pilot need not wait
for all of M4. For each work scope record either an exercised recovery recipe
or the exact reason it is still unproven and its next permitted action. A
blocked dependency propagates to every plan requiring it. Never imply coverage
by placing a scope in a wave.

## M5 · Make recovery proof recur

- [ ] Schedule local isolated drills using the same reader and trusted
  recipes as M2. Start with weekly rotation of critical work, monthly other
  work and quarterly personal samples. Exercise independent copies and
  older generations. Re-evaluate cadence against measured capacity. A new
  recipe or image invalidates applicability to changed captures while
  leaving older point-specific evidence intact.
- [ ] Isolate each run in a fresh disposable lab, no production routes or
  broad credentials, integrations and schedulers disabled. Use only approved
  material. Sensitive production-derived samples require a suitable local
  handling decision. Otherwise use synthetic fixtures and label them.
  Bound CPU, disk, elapsed time and concurrency. Destroy the workspace,
  quarantine cleanup failures and do not publish secrets or customer data.
- [ ] Emit independent worker heartbeat, expected scope, source age, copy
  age, objective margin, read coverage, last drill, pending resume, held
  bytes and expiry errors. Keep labels bounded to opaque service, instance
  and reason. An external monitor must notice loss of the entire controller.
  Deduplicate related symptoms. Route to the affected service and playbook.
- [ ] Exercise missing worker, stale copy, failed notification delivery,
  partial upload, missing catalog, corrupt bytes, wrong key generation,
  incompatible release, dead helper and clean restore with failed cleanup.
  Record detection delay, remaining loss budget and recovery duration.

## M6 · Discover drift before it affects recovery

- [ ] Parse reviewed private Compose entrypoints, includes, profiles, named
  volumes, host inventory, stack ownership and route declarations offline.
  Never ingest secret files or infer authority from a mount. Model inactive,
  setup-only, retired, rebuildable, shared and externally managed state.
  Keep one owner per dataset and separate consumers. Include host state
  outside Compose in the private register.
- [ ] Compare current and proposed revisions. Generate a report per affected
  service with changed image or volume, impacted proof, excluded state,
  current recipe owner and smallest meaningful drill. Integrate as information
  in the established automatic change flow. No new manual CI trigger or
  blanket merge gate. Never grant automatic file access or start containers.
- [ ] Test new uploads beside a database-only plan, changed major, renamed
  mount, disappearing service, two instances with identical names, stale
  observation, a stopped analytics stack and a dependency cycle. Historical
  drill versions differ from declared tags. Compare Gitea 1.27.1 with
  the literal Compose tag `28.5.0`, Audiobookshelf 2.x with 3.0.1 and
  Cal.com on PostgreSQL 16 with 18. Verify image identity in isolation
  before assuming a tag resolves. Unknown compatibility stays
  unproven. Missing payload or inconsistent source fails the capture.

## M7 · Finish the inventory and exercise site loss

- [ ] M7.1 · Personal wave. Reconcile photo library originals, uploads and database
  with a sampled album and original hash. Cover finance and each tenant's
  attachments and ingestion state separately. Recover automation with
  actuators disabled, health archives with aggregate-only checks, recipes,
  reading archives, collections and unique NAS files with ACLs. Promote
  any work records to work policy immediately.
- [ ] M7.2 · Convenience wave. Capture valuable books and media metadata,
  subscriptions, admin profiles, custom dashboards and unique SRE state.
- [ ] M7.3 · Rebuild collectors, runners, caches and disposable statistics. Demonstrate
  a fresh rebuild. Keep explicitly accepted exclusions with their rationale.
- [ ] Run a disconnected site-loss exercise with synthetic fixtures first.
  Start the clock before getting the kit. Recover minimum network and
  storage, independent credentials, business apps, then bulk data. Measure
  time to useful work and full recovery separately. Record bandwidth,
  reserve space, competing restore paths and human intervention. Simulate
  losing the primary operator's device. Revise the runbook after the exercise.
- [ ] Publish a per-scope matrix of tested, partial, blocked, rebuilt,
  externally evidenced or consciously excluded. Any missing scope is unknown.
  Report unmet work objectives even if every other scope passes.

## Per-service rollout and recovery from a failed rollout

1. **Prepare.** Inventory the existing schedule owner, overlapping physical
   resources, required uptime, latest retained evidence and explicit recovery
   kit. Verify the replacement capacity and identities in isolation. Never
   expose the new executor to production during a local test.
2. **Local proof.** Use the exact release recipes and the repository drill
   process. Record source cut, proof scope, independent copy read and costs.
   Fix unknown coverage before claiming success. Keep Proxmox operating.
3. **Provision.** For authorized deployment, use the normal application
   release and infrastructure review paths. Separate private deployment
   changes from public source changes. Use existing automatic CI events
   only. Never run Ansible manually, dispatch or rerun CI, or repurpose a
   workflow for host execution. For protected Gitea merges follow the
   installed delegation skill and merge the reviewed head without force.
4. **Transfer.** Begin with one service. Allocate the new schedule disabled.
   Drain and fence the previous owner before enabling the replacement.
   Never overlap lifecycle operations or prune prior media. Use only
   authorized non-destructive preflight and backup operations. Confirm the
   next scheduled occurrence, actual copy receipt, observation time and
   alert visibility. Mark any missing fact explicitly.
5. **On failure.** Stop new claims, reconcile in-flight work, confirm any
   paused source resumed, protect all media and suspend expiry. If authorized,
   restore the previous known-good deployment and schedule ownership as a
   separate operational rollback only after the new owner is fenced. Never
   point older software at a v2 store or silently enable a second scheduler.
   If safe ownership is uncertain, leave it blocked and alert the operator.
6. **Retire.** Keep historical media untouched under separate custody. Never
   delete it as a cutover step. No compatibility implementation is included.
   Update the private register and public contract docs without private
   evidence. Distinguish fixture proof from proof of a specific real point.

## Evidence template

| Record | Required content |
| --- | --- |
| Scope | Service and instance ID, objective, dependencies, exclusions, authority and milestone |
| Source | Code, infrastructure and plan revisions, software identities, observed cut time and consistency method |
| Copies | Independent identities, read results, freshness and holds. Use redacted references outside the private ledger |
| Proof | Lab identity, fixture or approved sample, assertions, timing, restart and cleanup results |
| Execution | Focused tests, review findings, repairs, applicable drill and gates with exact commands and outcomes |
| Rollout | Owner before and after, scheduled outcome, monitoring evidence, rollback decision, unresolved risks and next action |
