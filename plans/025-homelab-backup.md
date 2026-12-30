# 025 · One console, local backup execution

**Historical pilot.** [Plan 026](026-workers-and-services.md) proposes
replacing central SSH pulls and tag-based scheduling with local workers
and direct service schedules. The results below describe the pilot only.

**All five milestones complete in isolation · 30 December 2026.** [Audit and measurements](025-audit.md)
select `078d970` for development and restic for the isolated billing pilot.
[The isolated billing pilot](#milestone-2--isolated-billing-evidence) passed.
The [operator console](#milestone-3--operator-console) passed desktop and
phone exercises. The [remote capture drills](#milestone-4--remote-capture-in-isolation)
recovered four service fixtures. [Work recovery](#milestone-5--work-recovery)
passed two fresh restores per priority instance. See [per-service limits
and rollback](025-work.md) before considering a handover.
**No live job is ready to move on this evidence.**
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

## Milestone 2 · Isolated billing evidence

Local branch `feat/025-backup` starts at `078d970`. The original lab remains
at `941fa0c`. This experiment takes only its private staging, billing files,
pinned local restic adapter, offline verification and isolated test fixtures.
One pilot process runs APScheduler against a disposable SQLite job and tag.
The lab advances the next fire time. The only other timed action is the
heartbeat. No web application, background maintenance, independent repository
or deployed service participates. The existing installations remain untouched.

### Checks before the image drill

From backend, the first billing and scheduler tests failed on missing
imports. The first repository-swap and interrupted-history checks failed on
an accepted swapped repository and a cleared generation ID. Both passed
after rechecking identity before the pause and before publication, preserving
the ID and reconciling uncertain writes before retry. Normal publication
requires nine logical reads per point, regardless of retained history.
Three cuts in the instrumented store needed 27 reads and no inventory scans.
The pilot reads the exact manifest, four sidecars and four members.
Uncertain writes still require a listing. A partial or duplicate match blocks
success. File retention is bypassed for these snapshots.

```sh
PATH=/tmp/hb-promtool-MMa60Qpe:$PATH HB_RESTIC_BINARY=/tmp/hb-tools/usr/bin/restic .venv/bin/pytest -q -s --tb=short tests/test_primary.py tests/test_billing_limits.py tests/test_pilot_monitoring.py tests/plugins/test_billing_files.py tests/plugins/test_invoiceninja_composite.py tests/integration/test_billing*.py tests/integration/test_primary_restic.py tests/test_api/test_metrics_api.py tests/test_core/test_scheduler*.py
```

131 passed and the opt-in image test skipped in 45.18 seconds. A lost
reply after writing a real 128 MiB payload left one encrypted snapshot,
`ab939c63f0011cfe8f9a235e9a42b93ec072495f874a0c14317c44229402f09a`.
Write through reconciliation took 14.98 seconds, offline extraction and
attachment hash verification took 10.27 seconds. The 64 MiB SQL and 128 MiB
combined payload limits accepted equality and rejected one byte over.
Staging reserves an extra bounded MiB for sidecars and manifest.
A partial write to `/dev/full` produced kernel ENOSPC. A separate disposable
16 KiB tmpfs filled during the 32 KiB dump below. Both left only the scratch
marker and resumed the fixture writers.

```sh
unshare --user --map-root-user --mount -- .venv/bin/python - <<'PY'
import errno, subprocess, tempfile
from pathlib import Path
from tests.test_billing_limits import _capture, _dump
with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    scratch = root / "scratch"
    scratch.mkdir(mode=0o700)
    subprocess.run(["mount","-t","tmpfs","-o","size=16k,mode=0700","tmpfs",scratch],check=True)
    try:
        with _capture(root, _dump(32768)):
            raise AssertionError("Unexpected publication")
    except OSError as error:
        assert error.errno == errno.ENOSPC
    finally:
        subprocess.run(["umount",scratch],check=True)
PY
```

The [external rules](../deploy/monitoring/pilot.rules.yml) ran in promtool
3.17.0 with simulated scrape loss, missing or zero series, stalled heartbeat,
stale billing cut and recovery. Heartbeat and cut expire after five and
25 minutes respectively, evaluated every five minutes. This proves rule
behavior in a separate process. The declared monitoring stack shares Docker's
failure domain. An independent evaluator and notification delivery during
actual host loss have **no live proof**. No rules were provisioned.

### Review and repair

- Standards review identified implicit Docker socket selection and untested
  kit handling. The importer now requires an explicit local socket and rejects
  the system default. Added mocked import, tampering and identity tests.
  Declared manual recovery, bound application boot to the in-memory
  `RestoreService` destination and narrowed staging to writer pauses.
  The source callbacks remain explicit at the capture boundary so tests can
  independently interrupt each operation.
- Spec review found a late-publication race, shared web startup risk,
  detached asset unpacking gap and a repository identity race. The restic
  subprocess inherits the schedule lock until exit. Restart closes interrupted
  attempts for that job and reconciles prior publication with no new pause.
  The worker rechecks repository identity after readback. The detached
  reader unpacks assets. A new test held the lock in a surviving child,
  rejected an overlapping replacement and allowed a retry after child exit.
  The reviewer's high-priority recheck cleared the two scheduling findings.
- `uvicorn app.api.metrics:pilot_report --factory` serves only authenticated
  metrics from the read-only disposable `catalog.db` and heartbeat in the
  same directory. It cannot reconcile jobs or start timers. The existing
  management application still owns its own `homelab_backup.db`. Never
  point it at the pilot. Manual dispatch and schedule editing for the new
  path belong to milestone 3. No pilot worker is enabled on startup.
- The isolated rule replay also passed from `deploy/monitoring` with
  `unshare --user --map-root-user --net --pid --fork --mount --uts -- /tmp/hb-promtool-MMa60Qpe/promtool test rules pilot.test.yml`.
  This separate network and PID namespace still uses the same physical
  host. Deployment requires a monitored location that survives Docker loss.

From backend after repair, 37 passed and one image drill skipped in 46.27 s.
The 128 MiB case kept exactly one snapshot
`d0bfbd5736d6cfdc91090090555542bd7deed2aee7eaa83201978338bb672661`.
The interrupted run through reconciliation took 17.26 s. Reading, verifying
and unpacking the detached payload took 11.72 s.

```sh
HB_RESTIC_BINARY=/tmp/hb-tools/usr/bin/restic .venv/bin/pytest -q -s tests/test_primary.py tests/test_offline_kit.py tests/integration/test_primary_restic.py tests/integration/test_billing_drill.py tests/test_billing_limits.py --tb=short
```

### Disconnected drill

Used a temporary directory `d=$(mktemp -d /tmp/hb025.XXXXXXXX)`, private
`run` and `config` directories, and the rootless startup command in
[the earlier experiment](024-v2/evidence.md#disconnected-kit). Checked
zero images, zero containers and rootless security options before importing.
Used the three [image references](024-v2/billing.md) in invoice, MySQL and
nginx order in `/tmp/hb-pins`. From backend with the two sockets distinct:

```sh
export DOCKER_HOST=unix:///run/user/1000/docker.sock
docker build --target reader -t hb-reader-lab:025 .
digest=$(.venv/bin/python scripts/offline_kit.py create "$d/kit" reader=hb-reader-lab:025 invoice=$(head -1 /tmp/hb-pins) mysql=$(sed -n '2p' /tmp/hb-pins) nginx=$(tail -1 /tmp/hb-pins))
export DOCKER_HOST="unix://$d/docker.sock"
.venv/bin/python scripts/offline_kit.py verify "$d/kit" "$digest"
.venv/bin/python scripts/offline_kit.py import "$d/kit" "$digest" >"$d/images.json"
export HB_READER_IMAGE=$(.venv/bin/python -c 'import json,sys; print(json.load(open(sys.argv[1]))["reader"])' "$d/images.json")
RUN_BILLING_DRILL=1 HB_RESTIC_BINARY=/tmp/hb-tools/usr/bin/restic .venv/bin/pytest -q -s tests/integration/test_billing_drill.py -x --tb=short
```

Kit digest `f23961da1cb4ee73d9effe276b26874302306ede37f1ca65747d6d9f030b8033`.
Reader `sha256:f1f89bbd90d9fa19dacdfbd2e294294a72866f54b7e3a5a199c9ce83c63d5bf1`.

All six image checks passed in 192.01 seconds. The two real APScheduler
dispatches used different invoice totals and attachments in separate source
cuts. The application payload was 489,886 bytes each time. Only the separate
size-limit test exercised 128 MiB. Exactly two restic snapshots survived.
Removed the source containers, worker scratch and disposable SQLite catalog.
Supplied only detached read-only storage, the two offline keys, independently
retained point identifiers and an empty output directory to each reader.
Incorrect repository and application keys each produced a blocked result and
no extracted files. The verified image unpacked both original documents.
The application in each fresh destination read the expected invoice, total,
decrypted field, document and logo after restart. Both rejected a missing
attachment and the second rejected the first cut's document.

| Cut | Writer pause | Scheduled run | Document available | Billing usable | Restart checked |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2026-12-29 20:12:16 UTC | 3.49 s | 16.97 s | 11.53 s | 35.20 s | 42.22 s |
| 2026-12-29 20:12:35 UTC | 3.35 s | 16.67 s | 10.41 s | 35.31 s | 42.17 s |

The recovery clock starts with the kit imported. Image retrieval, provisioning
and operator time are excluded. Cron was advanced in the fixture to avoid
waiting 15 minutes. No ongoing scheduling, NAS access controls, off-site copy,
key custody or interruption budget is inferred from those timings.

- Repository `eeb917e93a6c8a5fe6f7eb045ac8677786cd881928612ea8de5c863ec1d4e58e`
- Capture `eeb7ef4a-0ca4-4712-860c-433540771e40` produced snapshot
  `d15a64a2210d1f196befdaa5d334c46a9829d76b706ae7451dffc001e93a670c`,
  manifest `a2e9f43a70c2352f27741715b40ded967459ff80e9fbe05e33be666151644698`,
  restored into `9a88f6aa-2da9-4956-809b-f4f255cbd1dc`.
- Capture `2924f5ad-83be-4bbe-bd41-cfcd7b4d157b` produced snapshot
  `588b6f410b40b3879602d0c767591a711fc7c08ed134dd8e2dc4614e5abdec9f`,
  manifest `27ceb80fa60fd309325bfc2c42daa668a2fb730ada8b29f0de3c44a2e08dcebd`,
  restored into `5903d050-7e51-45c1-bb96-6d0906fccdee`.

`docker ps -aq`, `docker volume ls -q` and
`docker network ls --filter type=custom -q` all returned empty on the lab
socket. Stopped that daemon and removed its data and temporary kit. Only
the build tag remains in the local development image cache.

### Repository checks

- `backend/.venv/bin/python backend/scripts/check_version.py` returned 0.4.4.
  From backend, `.venv/bin/mypy app && .venv/bin/black --check app tests && .venv/bin/isort --check-only app tests`
  passed. Mypy checked 118 files. Two empty test package markers were removed
  after this check.
- From frontend, `npm run lint && npm test -- --run && npm run build` passed
  76 tests in 12 files. Vite warned about the existing 618.66 kB JS chunk.
- From backend, `PATH=/tmp/hb-promtool-MMa60Qpe:$PATH .venv/bin/pytest -q --tb=short`
  initially stopped during collection. Two newly added empty package
  markers had changed imports of the existing restore lab. Removed both.
  `.venv/bin/pytest -q --collect-only tests/integration/test_vaultwarden_docker_drill.py tests/plugins/test_calcom_plugin.py tests/integration/test_billing_drill.py tests/test_services/test_restores_service.py --tb=line`
  collected 52 tests. No image or runtime change was needed.
- The full run after the collection repair received SIGTERM at 62% with
  1,171 outcomes and no test failures. Cause unknown. The process was gone.
  `.venv/bin/pytest --collect-only -q` listed 1,838 unique cases. The first
  977 cases before SFTPGo accounted for 958 passes and 19 opt-in skips.
  Restarted at the beginning of the interrupted file. All remaining 861
  cases passed in 176.39 s across 63 files. Counting each case once gives
  **1,819 passed, 19 skipped** across two invocations. The opt-in restic
  and billing exercises passed separately as recorded above. Other image
  drills were outside this change. The browser workflow belongs to M3.

```sh
# From backend with the collected list saved at "$d/collected"
mapfile -t files < <(awk -F'::' '/^tests\/plugins\/test_sftpgo_plugin.py::/{resume=1} resume && /^tests\/.*\.py::/{print $1}' "$d/collected" | uniq)
PATH=/tmp/hb-promtool-MMa60Qpe:$PATH .venv/bin/pytest -q --tb=short "${files[@]}"
```

**Boundary.** The isolated billing pilot passed. Keep the two real backup
installations and Proxmox coverage unchanged. The lab exclusively supplies
the pinned disposable application, local scratch and test credentials.
The real worker binding, offline operator access, infrastructure permissions,
loss-of-host notification delivery, scale and live pause authorization
remain unproven. No production rollout, backup inspection, restore, deletion,
replication, manual CI or Ansible operation took place.

## Milestone 3 · Operator console

Local commits `8bbb9c3` and `2748326` on `feat/025-backup`. The first screen
answers three questions for each configured service. When was it exported,
which backup was verified and which copy passed a restore test? Work comes
first, then problems within each priority. Use the `Work` tag directly or
through a group for shared plugins. Dedicated work plugins are
`invoiceninja`, `invoiceninja_composite`, `gitea`, `calcom`, `hindsight` and
`sftpgo`. The console has no discovery feed for missing services. The
[audit](025-audit.md) remains the inventory for coverage work.

A failed attempt can coexist with a verified older copy. The dashboard
only displays allowlisted failure reasons. Other failures offer a link
to the run without exposing arbitrary diagnostics. A completed scan can
reject a file, which differs from waiting for a scan. Only a fresh, complete
file observation counts. Billing uses the verified source cut for age and
records worker readback at publication. The console cannot assert current
snapshot availability from that receipt. Restore tests are linked by
target-run ID. A test of a different copy never satisfies **Untested**.
Offline lab results are separate evidence. They do not populate a real
operator catalog.

### One schedule owner

The isolated console and worker share the existing disposable SQLite
catalog. Trusted fixture code binds a single job and target by ID on both
engines. The web API edits the job and queues one run in the existing
`Run` table. Concurrent clicks return the same active run. The worker
checks every two seconds, refreshes cron and uses its existing APScheduler
executor and exclusive scratch lease. No new daemon, broker or remote
protocol. The worker owns UTC cron. Normal web jobs use Asia/Singapore.
A mixed pilot tag blocks dispatch. Web restart leaves worker-owned runs
alone. Disabling cron retains manual execution. The Jobs page identifies
the scheduler, links each requested run to live history and shows that
pilot expiry is disabled.

This binding exists only inside isolated tests. The browser fixture
disables application startup, uses synthetic proxy identity and source
data and supplies no live credentials or mounts. It exercises a memory
store. The separate disconnected drill exercises real encrypted storage.
The installed web scheduler and the production data paths remain unchanged.
Do not repoint the normal web process at a pilot database.

### Focused checks and repair

From backend the four new control cases initially failed, as did the
new evidence tests. After implementation the following suites passed
85 and 14 cases respectively.

```sh
.venv/bin/pytest -q --tb=short tests/test_primary.py tests/test_core/test_scheduler_execution.py tests/test_core/test_scheduler_maintenance.py tests/test_api/test_jobs_api.py tests/test_api/test_scheduler_integration.py tests/test_services/test_jobs_service.py
.venv/bin/pytest -q --tb=short tests/test_services/test_protection_service.py tests/test_api/test_protection_api.py
```

From frontend the initial work-order test reproduced the wrong first row.
The dashboard then passed 24 tests and the management pages passed 51.

```sh
npm test -- --run src/pages/tests/Dashboard.test.tsx
npm test -- --run src/pages/tests/{Jobs,Groups,Tags,Targets,Runs,Options,MaintenanceJobs}.test.tsx
```

Review compared `git diff cd8bfab...8bbb9c3` against the project rules and
milestone 3. Both reviewers identified synchronous manual execution
blocking the heartbeat. A deliberately blocked dump reproduced this.
The repair scheduled the manual cut separately on the same executor.
A schedule change and heartbeat now complete while the dump waits.

- Standards also caught proxy headers in the browser fixture. Only the
  loopback backend fixture supplies those now. The real client reads a
  synthetic CSRF cookie. Shared active states prevent queue and worker
  disagreement. A boolean drives the attention filter independently of
  label text.
- Spec identified a rejected copy displayed as pending and an older test
  masking proof of the newest verified point. Both have regression tests.
  Jobs labels the initial acknowledgement. The linked history refreshes
  while a run remains queued or running.

After repair 33 backend checks and 45 frontend checks passed. From backend
and frontend respectively, with the latter using Node 22 and Chromium
already installed, the commands were

```sh
.venv/bin/mypy --follow-imports=silent app/{core/scheduler.py,services/{jobs,protection}.py,primary/worker.py,api/jobs.py
timeout 70 .venv/bin/pytest -q --tb=short tests/test_primary.py tests/test_api/test_jobs_api.py tests/test_services/test_protection_service.py tests/test_api/test_protection_api.py
npm test -- --run src/pages/tests/{Dashboard,Jobs,Runs}.test.tsx
npm run test:browser
```

Both [browser exercises](../frontend/e2e/console.pw.ts) passed in 26.2 s
on the final code. Desktop used 1440 × 960 in light mode. The phone
emulation used 390 × 844 in dark mode. Each changed cron, requested a
manual backup and followed its exact run to success, reopened history,
created a group, assigned a member by keyboard, verified persistence
after reload, created a tag and previewed retention. The absent file
repository suspended cleanup. No deletion request was sent. Each route
checked page width and saved a local screenshot. These were loopback
browser checks, with no physical phone or deployed ingress involved.

### Disconnected recovery on the changed scheduler

Repeated the [M2 kit and exact drill commands](#disconnected-drill)
once against the updated worker, using a new `d=$(mktemp -d /tmp/hb-ui.XXXXXXXX)`.
The disconnected daemon started with zero containers and images and
reported rootless mode. The kit digest was
`26a927216f67a1f21ae4b2ca75269c2037de4221046a070e3f469aac9fecd539`.
The reader was
`sha256:93b3e79aca6be7fa452fd13ea4917e6be3e2521ad2108a95efec9d41011fc274`.

**6 passed in 199.81 s.** Both scheduled cuts had 489,885 bytes of
application data. After removing the source, catalog and staging area,
each restored application read its own invoice, total, encrypted field,
document and logo after restart. The wrong repository and application
keys failed closed. Both missing documents and a cross-generation swap
were rejected. The two snapshots were
`7846ab1e964fcae80a0ddb0afd73f5ff7800a8a2328cbd1f085ea6e7cdaeffd5` and
`d76c49ebd5857810fcab39234420069251ce689dc655ee464b8391e2bae92ba8`.

| Source cut UTC | Writer pause | Scheduled run | Document available | Billing usable | Restart checked |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2026-12-29 20:43:34 | 3.45 s | 13.94 s | 8.47 s | 37.05 s | 44.27 s |
| 2026-12-29 20:43:50 | 3.53 s | 14.39 s | 10.06 s | 41.85 s | 50.02 s |

As in M2 these measurements start with the kit imported, using disposable
payloads and advanced fire times. The M2 cleanup queries found no containers,
volumes or custom networks. Stopped the dedicated daemon and removed its data
and kit. Reused M2 size-limit, ENOSPC and external rule evidence because
those contracts and fixtures were unchanged.

### Repository checks for milestone 3

- `backend/.venv/bin/python backend/scripts/check_version.py` returned 0.4.4.
  From backend, `.venv/bin/mypy app && .venv/bin/black --check app tests && .venv/bin/isort --check-only app tests`
  passed, covering 118 type-checked and 225 formatted files.
- From frontend, `npm run lint && npm test -- --run && npm run build`
  passed with 87 tests across 12 files. Vite still warns about the main
  JavaScript chunk, 615.16 kB minified and 187.17 kB gzip.
- The backend suite used three disjoint file lists to fit the execution
  window. The collected list and concatenated groups matched byte for byte.

```sh
# From backend, reusing the private directory after the drill
export PATH=/tmp/hb-promtool-MMa60Qpe:$PATH
.venv/bin/pytest --collect-only -q > "$d/collected"
tail -1 "$d/collected"
awk -F'::' '/^tests\/.*\.py::/{print $1}' "$d/collected" | uniq > "$d/files"
awk -v d="$d" 'BEGIN {part=1} /test_postgresql_plugin.py$/ {part=2} /test_sftpgo_plugin.py$/ {part=3} {print > (d "/group" part)}' "$d/files"
cat "$d"/group[123] | cmp - "$d/files"
pids=()
for part in 1 2 3; do
  mapfile -t files <"$d/group$part"
  .venv/bin/pytest -q --tb=short --basetemp="$d/tmp$part" -o cache_dir="$d/cache$part" "${files[@]}" > "$d/tests$part.log" 2>&1 &
  pids+=("$!")
done
result=0
for pid in "${pids[@]}"; do wait "$pid" || result=1; done
grep -E '^FAILED |[0-9]+ passed|^ERROR ' "$d"/tests[123].log |tail -14
exit $result
```

Of 1,848 collected tests, the first pass had **1,828 passed, 19 skipped
and one failure**. Group 1 had 550 passes, 19 skips and one failure in
213.42 s. Groups 2 and 3 passed all 407 and 871 cases in 152.05 s and
287.64 s. The skips were opt-in integration cases. The exact billing
exercise passed separately above.

The existing Invoice Ninja cancellation test failed at
`blocked_request_cancelled.is_set()`. It starts a 10 ms wall-clock deadline
before artifact validation and setup. An earlier timeout under load could
leave the event unset. The available evidence cannot establish the exact
cause. The production timeout is 120 seconds. Neither the plugin nor its
test changed in this milestone. The single reproducer passed in 0.36 s.

```sh
PATH=/tmp/hb-promtool-MMa60Qpe:$PATH .venv/bin/pytest -q --tb=short tests/plugins/test_invoiceninja_plugin.py::test_restore_marker_request_is_cancelled_by_the_fixed_marker_deadline
```

**Boundary.** The console and the disposable worker were exercised together.
Keep Proxmox and both existing installations running. No live backups were
inspected, scheduled, migrated, restored or deleted. No deployment, manual
CI or Ansible operation took place. Next is milestone 4, isolated NAS and
DMZ capture, with interruption and writer-resumption checks. No remote
execution or work-service handover has been approved by this evidence.

## Milestone 4 — remote capture in isolation

**Decision.** Keep the schedule on Docker for the experiment. Start a fixed
export on demand over restricted SSH. A central failure costs scheduled
captures until that worker returns. A remote scheduler would change this
tradeoff but would add another job owner. No service has been moved. Its
loss budget and the permitted route must be checked before handover.

[The worker](../backend/app/primary/pull.py) uses the existing job records,
a local lease, private staging and restic. The [loopback fixture](../backend/tests/integration/test_remote_ssh.py)
supplies a separate pinned host key and client identity per source. The only
request value is a fresh UUID. OpenSSH forces a fixed command without a TTY
or forwarding. A private namespace exposes the test reader code, the pinned
service roots or PG client image and socket, and writer control where needed.
The remote helper cannot mount the repository or see the client's private
keys. No web route, general Docker socket, broker or new daemon was added
to the application. The disposable SSH server runs only during the tests.

The [export](../backend/app/primary/exporter.py) is a canonical header
of at most 4 KiB followed by exact bytes, bounded at 128 MiB. It is buffered
in memory on each end. The SSH command has a 60 s deadline. A wrong host,
release, source, request ID, size, hash, exit status or UTC cut outside the
request window fails closed. This assumes synchronised clocks. PostgreSQL
uses the pre-dump time as a conservative lower bound. The worker persists
intent before staging. Only readback of the selected, encrypted manifest,
sidecar and full payload earns success. Lost replies trigger a lookup of the
exact generation and digest before contacting the source again. A missing
point permits a new cut. A partial, ambiguous or changed point blocks it.

### Failure tests and limits

- Cal.com uses an online PG18 custom dump. The other fixtures combine
  SQLite and files. A database-only export could split a record from its
  attachment, package or audio. The [guard](../backend/app/primary/barrier.py)
  holds an exclusive local file lock for at most five seconds under normal
  host scheduling. Each cooperating writer holds the shared lock during a
  complete update. The guard checks a prior and subsequent heartbeat with
  two-second readiness limits. No bytes leave before the fresh pulse.
- Killed the helper and SSH client separately. A closed pipe or expired
  deadline releases the lock locally. A dead writer left a persistent
  `resume-required.prom` alarm, blocked another pause and earned no
  snapshot. Promtool simulated a missed deadline on the DMZ while the
  NAS recovered. The rule fired on the first five-minute evaluation after
  expiry and cleared on removal. Actual collector permissions, labels,
  availability and delivery away from Docker remain untested.
- Killed the central scheduler mid-pause. The writer recovered and no
  remote job ran over a missed interval. The next central tick closed the
  abandoned attempt and succeeded. Separate tests rejected a truncated
  stream with a clean SSH exit and complete bytes with a failed exit.
- **Applicability.** The cooperative lock is a fixture technique. None
  of these third-party applications has been shown to honour it. A real
  job still needs a proven consistent native export or control of every
  actual writer, including background jobs, and a measured pause budget.
  Device and inode checks bind the lab's mounts, database or socket for
  the life of the fixture. They cannot identify the intended live instance
  across upgrades. Production versions, approved SSH routes, NAS permissions,
  sizes, key custody and full application restores remain open.

### Review and repair for milestone 4

**Standards.** Three findings. The highest priority was bypassing the
test-only recovery dispatcher. Detached recovery now uses
[RestoreService](../backend/tests/restore_lab.py) with a new in-memory
catalog, a fixture-bound destination and negative checks for wrong IDs
and services. Restricted the source socket after seeding to the read-only
exporter role. Shared interrupted-run handling preserves finished children.
A new regression test first reproduced the overwritten success. The reviewer
cleared the dispatch fix on recheck.

**Spec.** Three findings. The highest priority was accepting a different
valid source under the same label. The forced command now checks the pinned
roots and database or socket and reports its own fixture version. Limited
Speakr mounts to instance and uploads. The socket restriction also addresses
this review's access finding. A cooperating writer now changes the WAV and
SQLite reference in separate writes under the lock. The test compares
the restored WAV to the cut and observes subsequent writes. Source swap,
administrator login and missing real mutations all failed the new tests
before repair. The reviewer cleared source binding on recheck.

### Reproduce the isolated checks

From backend on a disposable Linux development host with OpenSSH, bubblewrap
and the pinned local PG18.7 image. The temporary image container was never
started. The two PostgreSQL clusters used private sockets and no host port.
Use distinct private directories for this extraction and the billing kit.

```sh
export DOCKER_HOST=unix:///run/user/$(id -u)/docker.sock
d=$(mktemp -d /tmp/hb-pg18.XXXXXXXX)
export HB_PG18_ROOT=$d/root
mkdir -m700 "$HB_PG18_ROOT"
id=$(docker create --pull=never --network=none --entrypoint=/bin/false sha256:8b91ad9fee480dd9c050dd82285299bd6922db2a7cf19afb00fdb936ec561ce5)
docker export "$id" | tar -C "$HB_PG18_ROOT" --no-same-owner -xf -
docker rm -v "$id"
export PATH=/tmp/hb-promtool-MMa60Qpe:$PATH
export HB_RESTIC_BINARY=/tmp/hb-tools/usr/bin/restic RUN_REMOTE_DRILL=1
.venv/bin/pytest -q --tb=short tests/test_remote_nas.py
.venv/bin/pytest -q --tb=short tests/test_remote_dmz.py
.venv/bin/pytest -q --tb=short tests/test_remote_pull.py tests/test_remote_barrier.py tests/test_primary.py tests/test_pilot_monitoring.py tests/integration/test_remote_ssh.py -k 'not detached_service_recovery'
.venv/bin/mypy --explicit-package-bases --follow-imports=silent app/primary/{pull,reader,worker}.py tests/{remote_dmz,restore_lab,test_remote_barrier}.py
.venv/bin/pytest -q --tb=short tests/test_remote_pull.py tests/test_remote_barrier.py tests/test_primary.py tests/test_remote_dmz.py tests/integration/test_remote_ssh.py -k 'not detached_service_recovery'
.venv/bin/pytest -q --tb=short -s tests/integration/test_remote_ssh.py -k detached_service_recovery
unset RUN_REMOTE_DRILL HB_PG18_ROOT HB_RESTIC_BINARY
```

The NAS and DMZ fixture suites passed 8 and 7 cases. The first focused
run passed 56 in 67.93 s, including the external rules. From
`deploy/monitoring`, `/tmp/hb-promtool-MMa60Qpe/promtool test rules pilot.test.yml`
also passed independently. After review, focused mypy passed and the changed
tests passed 65 in 69.27 s. Both focused runs excluded the four recovery
cases below. These totals overlap.

### Detached remote recovery

**4 passed in 77.79 s on `98721b1`.** Each real restic commit lost its
reply. Each first attempt stayed failed. With the source endpoint disabled,
the next tick found and verified exactly one snapshot. The test then removed
the SSH host, source, scratch and SQLite catalog. The [offline reader](../backend/app/primary/reader.py)
reopened the repository with its key, identity and retained selection
(source, snapshot and manifest digest). Each clean test destination verified
the recovered data. The remote checks used the reader library from the
backend environment. The packaged reader CLI remains billing-only.

| Fixture | Payload bytes | Evidence after recovery |
| --- | ---: | --- |
| NAS Vaultwarden | 39,165 | Note, linked attachment and Send bytes, existing staging validation |
| NAS Gitea | 10,368 | Fresh Git clone, HEAD content and package consistent with SQLite and dump |
| DMZ Speakr | 28,943 | Transcript, hash-matched recording and pending session with chunk, GPU lease excluded |
| DMZ Cal.com | 3,087 | PostgreSQL 18.7 dump restored in a new 18.7 cluster, booking joined to event |

These are deliberately small fixture schemas. No claim of full application
recovery follows from any of these four checks. Snapshot IDs in table order:

```text
82fbd21058faf04c24617391af04b3441b37809baaefeb712b349609b77297ac
a049791384a08b1066c14fd483a0a312346e9808137ad91dfa2c56646c209b94
150a0acf0d75d4f8e8999ee2627200ead0ee1c3077729772895a9f7550d08a5c
7db32a0b6a2eb2c230703505cfa9967a6691433aa295fb63b37082b4eb206cfb
```

### Shared billing recovery

The billing job and remote captures now share the interrupted-run update
and generation lookup. Repeated the [M2 commands](#disconnected-drill) once,
with `d=$(mktemp -d /tmp/hb-pull.XXXXXXXX)`. The network-isolated rootless
daemon started with zero images and containers. The new kit digest was
`9224cbc7b80285b95e4edf77915d992a45e6d429c2a007959e0fada89c3f41a9`.
Reader `sha256:2e1e14c8fd552abe963e99ba16a0336bffd13dfb8a1c12528f5caad924e89a1c`.

**6 passed in 205.34 s.** Two scheduled captures of 489,885 bytes each
survived source removal, offline extraction and application restart in
different destinations. Wrong keys, missing documents and a swapped
document were rejected. Timing excludes kit preparation as in M2.

| Source cut UTC | Writer pause | Scheduled run | Document available | Billing usable | Restart checked |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2026-12-29 21:08:47 | 3.17 s | 17.11 s | 13.85 s | 44.21 s | 51.10 s |
| 2026-12-29 21:09:06 | 3.20 s | 17.73 s | 11.64 s | 41.34 s | 47.41 s |

Snapshots `deeee50f707d607eaeba14619b09562231d509abd240520ffb60d5aea6033525`
and `06286ce800cbfa304786023550c5d5453da6ca819de2e33cb3c6712de3722cf8`.
The M2 cleanup queries found zero containers, volumes and custom networks.
Stopped the temporary daemon and removed its data, kit and the separate
PG18 extraction. The local development reader build tag remains.

### Repository checks for milestone 4

- `backend/.venv/bin/python backend/scripts/check_version.py` returned 0.4.4.
  From backend, `.venv/bin/mypy app && .venv/bin/black --check app tests && .venv/bin/isort --check-only app tests`
  passed with 121 type-checked and 236 formatted files.
- From frontend, `npm run lint && npm test -- --run && npm run build`
  passed with 87 tests in 12 files. The existing main chunk warning
  remains at 615.16 kB minified and 187.17 kB gzip. The UI and routes were
  unchanged. Reused the milestone 3 desktop and phone exercises.
- Repeated the [M3 backend groups](#repository-checks-for-milestone-3)
  with the same collection and byte comparison. To avoid the previously
  observed timing failure, ran its single case before starting the three
  groups and excluded it from the grouped invocation. It passed in 0.36 s.
  The changed commands in the M3 script were as follows.

```sh
# Before pids=()
case_id=tests/plugins/test_invoiceninja_plugin.py::test_restore_marker_request_is_cancelled_by_the_fixed_marker_deadline
.venv/bin/pytest -q --tb=short "$case_id"
# Inside the existing loop
.venv/bin/pytest -q --tb=short --deselect="$case_id" --basetemp="$d/tmp$part" -o cache_dir="$d/cache$part" "${files[@]}" > "$d/tests$part.log" 2>&1 &
```

**1,909 collected, 1,870 passed, 39 skipped, zero failures** including
the standalone case. Group 1 had 550 passes, 38 skips and one deselection
in 199.41 s. Group 2 passed 407 in 136.69 s. Group 3 had 912 passes and
one skip in 319.49 s. The opt-in SSH, PostgreSQL and billing evidence
above is separate. Other skipped integrations are unproven by this run.

**Boundary.** Paused before milestone 5, then took up Cal.com and both
Gitea instances first. Kept all existing jobs, Proxmox and historical coverage.
No real job, route, schedule, repository or writer was touched. No live
access, production restore, deployment, manual CI or Ansible was used.

## Milestone 5 · Work recovery

The [work lab](025-work.md) records each version, data assertion, gap,
reproduction command and rollback decision. All seven exercises use the
existing worker, repository and offline reader. They add no deployed
service, target, schedule, web restore endpoint or worker credentials.
The new source checks bind pull history to the instance and software.
The console treats a verified receipt as historical evidence. Current
repository availability remains unknown.

### Review and focused verification

- **Standards.** The initial Paperless fixture had an intake path during
  export. Disabled the server, inbox and workers on that source and checked
  the listening port before the cut. Replaced repeated reads of a single
  backup with two fresh captures into independent destinations per instance.
  Kept startup checks local because the applications signal readiness
  differently. The high-priority recheck cleared the intake issue.
- **Spec.** A changed source could inherit an earlier attempt's status.
  Two failing regression tests prompted recording the source before
  transfer and filtering successes and failures. The review also identified
  the intake issue and missing website bootstrap exercise. Both Gitea
  fixtures now clone a standalone Git bundle and serve a committed page
  before Gitea starts. The bundle shares the encrypted payload. Actual
  independent custody and a full site rebuild are still open.

From backend, using the [M4 PostgreSQL extraction](#milestone-4--remote-capture-in-isolation)
at `$d/pg` and the same pinned binaries, ran the following commands.
The first suite passed 116 cases with four detached tests deselected in
92.26 s. The overlapping repair suite passed 43 in 25.98 s. Mypy passed
on the 14 selected files. Exploratory strict checking of two additional
test modules reported missing types. The repository type gate covers
the application. The four separate detached SSH recoveries passed in
96.33 s with 15 other cases deselected.

```sh
export PATH=/tmp/hb-promtool-MMa60Qpe:$PATH
export RUN_REMOTE_DRILL=1 HB_PG18_ROOT="$d/pg" HB_RESTIC_BINARY=/tmp/hb-tools/usr/bin/restic
.venv/bin/pytest -q --tb=short tests/test_work_lab.py tests/test_remote_pull.py tests/test_services/{test_protection_service,test_jobs_service,test_safe_retention}.py tests/test_api/{test_jobs_api,test_protection_api}.py tests/integration/test_remote_ssh.py -k 'not detached_service_recovery'
.venv/bin/pytest -q --tb=short tests/test_remote_pull.py tests/test_services/test_protection_service.py tests/test_work_lab.py
.venv/bin/mypy --explicit-package-bases --follow-imports=silent app/primary/{exporter,pull}.py app/services/{jobs,protection}.py tests/restore_lab.py tests/test_work_lab.py tests/integration/{test_work_drill,work_*}.py
.venv/bin/pytest -q --tb=short -s tests/integration/test_remote_ssh.py -k detached_service_recovery
unset RUN_REMOTE_DRILL HB_PG18_ROOT HB_RESTIC_BINARY
```

The [disposable retention experiment](025-work.md#retained-generations)
recovered all four selected survivors before forget, after interruption
between forget and prune, and after prune. The pilot has no expiry job.
No old backup or schedule was removed.

### Application exercises

**14 passed** on the implementation through `9b43524`. See [the measured
runs](025-work.md#recorded-work-exercises) and [reproduction commands](025-work.md#reproduce-in-a-scratch-environment).
Monica and Speakr passed 4 in 551.36 s. Cal.com and the two separate Gitea
instances passed 6 in 589.12 s. The first Standard Notes capture stopped
before publication because the lab sleeper did not handle SIGTERM and
exited 137. A targeted stop probe confirmed a clean exit after adding a
signal handler. The corrected Standard Notes and Paperless group passed
4 in 588.73 s. No shutdown check was relaxed.

The groups ran concurrently. The capture clock includes building and
seeding a fresh source. These timings do not qualify the 60 s SSH deadline
or 128 MiB export cap. Transport tests used smaller fixtures. The full
application drills supplied bytes directly to the worker. Neither step
demonstrates a full-sized remote backup. For a real handover, measure the
intended source, verify all writers and keys, prove the route and compare
the central host outage with the loss budget first.

### Billing regression exercise

The [M2 procedure](#disconnected-drill) used a second disconnected daemon
starting with no containers or images. Kit digest
`32c6ec706fe2e6ad28896727570348404aef1404ad65713af08559cc0ed99e07`,
reader `sha256:2789ad10c2e057953d9de710ac99d2ed0f2a6be03f50a65d46043da867f691f1`.
The first run alongside the other image drills timed out waiting for
Invoice Ninja to start before the first capture. Cleanup left no containers,
volumes or custom networks. The retry used the same kit, command and
deadline on its own.

**6 passed in 288.92 s on retry.** Both 489,885-byte captures restored
into fresh destinations and passed restart checks. Wrong keys, missing
documents and the swapped attachment were rejected. Startup under
concurrent load remains unqualified. As in M2, timing excludes kit setup.

| Source cut UTC | Writer pause | Scheduled run | Document available | Billing usable | Restart checked |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2026-12-29 21:52:28 | 4.97 s | 20.32 s | 12.40 s | 54.46 s | 63.11 s |
| 2026-12-29 21:52:51 | 4.96 s | 20.92 s | 12.24 s | 51.26 s | 59.11 s |

Snapshots `9ec1946f9c56beec0c7cec21ebcf01b6fe5c581402026a000a1857d5a0e25782`
and `99b575181646097410bdbb315488b69c15a769abd7b96b78c24d9f86976938b7`.
The M2 cleanup queries returned no containers, volumes or custom networks
on either disconnected daemon. Both stopped cleanly.

### Repository checks for milestone 5

- From frontend, `npm run test:browser` passed both loopback exercises
  in 19.7 s. Desktop and emulated phone used the same workflows as M3.
  `npm run lint && npm test -- --run && npm run build` passed all 87 cases
  in 12 files. The main chunk warning remains at 615.16 kB minified,
  187.17 kB gzip.
- `backend/.venv/bin/python backend/scripts/check_version.py` returned 0.4.4.
  From backend, `.venv/bin/mypy app && .venv/bin/black --check app tests && .venv/bin/isort --check-only app tests`
  passed with 121 type-checked and 245 formatted files.
- Repeated the [M3 grouped commands](#repository-checks-for-milestone-3)
  with the [M4 single deadline case](#repository-checks-for-milestone-4)
  run first. The case passed in 0.32 s. The collected file list matched
  the concatenated groups byte for byte.

The first grouped invocation and temporary image cleanup both ended on
SIGTERM (143). No failure appeared in the saved progress. Kept only
completed files before the active file in each group. The first group
contributed 68 passes and 52 skips, the second 115 passes and no skips,
the third had no complete file. Repeated the incomplete files from their
start and ran the remainder with verbose progress. No partial file counts
are included. The lists `resume1`, `resume2` and `resume3` contain the
original file lists from `tests/plugins/test_bazarr_plugin.py`,
`tests/plugins/test_radarr_sonarr_lidarr_plugins.py` and
`tests/plugins/test_sftpgo_plugin.py` respectively through each group end.
In the same loop, with the same deadline case excluded, the commands were

```sh
mapfile -t files <"$d/resume$part"
.venv/bin/pytest -v --tb=short --deselect="$case_id" --basetemp="$d/restart$part" -o cache_dir="$d/cache$part" "${files[@]}" > "$d/result$part.log" 2>&1 &
```

Matched the resumed case names in order to the remaining collected IDs.
The three resumed portions reported 482 passes in 188.51 s, 292 in
77.70 s and 922 passes, one failure and one skip in 355.03 s.
**1,934 unique cases accounted for, 1,880 passed, 53 skipped and one
failure on the grouped gate.** Opt-in drills above have their own results.
Other skipped image tests have no new evidence.

The existing Termix concurrent mutation test exhausted its three stable
read attempts. The worker rejected the source and the fixture had no
published archive. The unchanged case passed alone in 7.82 s with the
original time limits. This leaves **1,881 distinct passes including the
retry** and an intermittent failure to investigate before relying on
Termix. The writer mutates the file every 20 ms for about three seconds.
Concurrent changes during a read can consume an attempt early. The exact
sequence in the failed run is unknown. The plugin and test were unchanged.
Termix remains deferred in the audit.

```sh
.venv/bin/pytest -q --tb=short tests/plugins/test_termix_plugin.py::test_termix_backup_retries_one_change_and_captures_the_stable_state
```

### Final boundary

The audit, scheduled billing pilot, desktop and phone exercises, remote
failure cases and seven application drills complete the isolated scope.
Kept all 21 plugins on the audited base. No automatic deletion, replication,
extra schedule owner or compatibility layer was added. Removed the two
temporary daemon stores and kits. Public image downloads and the reader
build tag remain in the local development cache.

**Leave both existing installations, their jobs and Proxmox in place.**
No live instance, backup or credential was examined. There was no deployment,
manual CI, Ansible run or production restore. The next candidate is a
separately authorised Invoice Ninja trial. First resolve key custody, real
size and pause limits, storage-enforced separation of append and prune,
and alert delivery when Docker is unavailable. Use the [rollback and
ownership procedure](025-work.md#rollback-and-coverage-boundaries). The
operator still manages independent copies and the site recovery plan.
