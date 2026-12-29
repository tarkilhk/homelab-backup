# 025 · One console, local backup execution

**Milestones 1 and 2 complete · 30 December 2026.** [Audit and measurements](025-audit.md)
select `078d970` for development and restic for the isolated billing pilot.
[The isolated billing pilot](#milestone-2--isolated-billing-evidence) passed.
Paused before the UI milestone. No job is ready to move.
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
