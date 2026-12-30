# Plan 025 · Milestone 1 · What can we safely reuse?

**30 December 2026 · Repository audit only.** Start the next isolated experiment
from `078d970` (M0), with its existing scheduler moved out of the web process.
Reuse the billing recipe, restic adapter and offline reader from the lab.
**No service is cleared for handover.** Leave the two installations, their jobs
and Proxmox protection alone. No live data, backup, credential or host was inspected.

## What the audit covers

I compared the plugin trees and operator workflows at `eea3d13` (v0.4.4) and
`078d970` with the reachable Compose files and host declarations in
`homelab-infra@5e19c473`. All 192 Compose identifiers from the earlier
[inventory](024-v2/rollout.md) still match. Fourteen declarations changed
since `f9348c08`, including Bitwarden's database and Prefect's setup client
moving from PG16 to PG18. An include, image tag or mount does not prove a
running service, readable path, deployed digest or working job. External
services and host-managed state come from the earlier inventory and Git
declarations. Their completeness is unknown.

The table accounts for **21 original plugins, 20 work scopes and 12 foundations**.
Some rows cover multiple instances. The first four work scopes below have a
proposed one-hour loss budget. The other work and foundation scopes have four
hours proposed. A dependency must meet the tighter budget if its loss would
invalidate newer work. These are planning assumptions, never observed coverage.

- D = Docker VM, N = TarkilNAS, Z = DMZ VM, C = claw. PG = PostgreSQL.
  A dash in the plugin column means no dedicated plugin. Unknown versions are
  marked `?`. A version without a digest still needs image identification.
- Access and pauses are **proposals**. Online means no planned stop. A writer pause
  means drain or suspend all relevant writers for one bounded cut, with local
  resumption. Unknown writer sets or pause limits block handover. All rows
  require offline access to the encrypted backup. The key column adds
  service-specific material. Keep credentials separate from the console.
- Evidence is historical, isolated unless marked old capture. “None” means
  no qualifying restore found. **Current live evidence is unknown for every
  row.** Keep means reuse the method, repair means close the stated gap, add
  means cover missing state, defer leaves any existing job untouched. A proof
  after the arrow is still required on the declared version.
- Sources are the plugin matrix at `078d970:docs/PLUGIN_COMPATIBILITY.md`,
  the historical drills in `078d970:docs/RECOVERY.md`, its changelog and tests, the [coverage ledger](007-coverage-ledger.md),
  [billing contract](024-v2/billing.md) and [lab results](024-v2/evidence.md).
  Component tests and older successful captures carry no automatic credit
  for a whole service.

| Scope | Plugin | Host and declaration | Data, proposed access and consistency | Keys or identity | Historical evidence → decision and missing proof |
| --- | --- | --- | --- | --- | --- |
| Invoice Ninja | invoiceninja | D 5.14.1, MySQL 8.4.13.1, nginx 1.31.11 | Database dump plus storage/app and public/logo via local reads. Pause web, queue, scheduled writers and schema changes for final pass | Matching APP_KEY and versions | 5.13.31 API import partial. Two 5.14.1 lab restores kept totals and document after restart → **repair** with lab composite, identify extra public/private roots and writers |
| Cal.com | calcom | Z 6.2.0, PG 18.7 | Local read-only online dump over restricted pull. Include event types, bookings and integration state | Encryption and auth secrets | 6.2.0 with PG 16.14 restored → **repair** for PG18, read a booking and event after restart with integrations disabled |
| Primary Gitea and registry | gitea | D 28.5.0 | Fixed local export with a writer pause. DB, config, repositories, hooks, LFS, issues, assets, packages and registry blobs | App secrets, signing and SSH host keys | 1.27.1 SQLite import, repository and package markers → **repair** blocked execution, verify DB engine, clone, read private issue and fetch package by digest |
| Standard Notes | — | D server b67de1ce, web dae356fc, MySQL 8.4.13.1, Redis 8.12.2, LocalStack 2026.12.0 | Pause sync, uploads and workers. Dump DB and read uploads together. Account for pending Redis and LocalStack work before excluding it | Server secrets, client password and recovery material | None. [Earlier design](004-standard-notes-composite.md) used another digest → **add** offline note decryption and linked file |
| NAS Gitea and registry | gitea | N 28.5.0 | Same fixed export on N, including NAS-only changes and package roots. Pause independently | Separate N app and SSH keys | 1.27.1 lab only → **repair** inventory mirrors versus originals, prove clone and package independently of D |
| Company website | — | Z Astro build ?, nginx 1.31.11-alpine | Read immutable release, authored assets and source revision together online. Include independent Git bundle and essential images | Deploy identity can be reissued, preserve build config | None → **add** serve last release offline without Gitea or registry |
| Paperless-ngx | — | D 3.6.3, Redis 8.12.2, Gotenberg 8.40.0, Tika 3.4.0.0 | Pause intake, drain persisted Redis queue or preserve pending work and consume files. Fixed native export of documents, originals and metadata. Rebuild converters from images, confirm shared PG binding | Secret key and any protected document credentials | None. [2.20.15 research](006-paperless-native-export.md) only → **add** qualify exporter authority, search and hash an original |
| Monica | — | D app and cron 4.1.2, MariaDB 12.3.4 | Pause web and cron, MariaDB-native dump plus storage tree | APP_KEY | None → **add** CRM activity and attachment together, verify ownership |
| Speakr | — | Z 0.12.17-lite, adapter c542ebf5d9e2 | Fixed local read of instance DB, uploads and pending chunks. Drain sessions and pause writers. Exclude transient GPU leases | Persistent app secret and deployment config | [0.10.3-alpha research](research/speakr.md) only → **add** recover transcript and matching audio, test disconnect during the pause |
| Metabase | — | D 0.66.2, shared PG network | Online dump of application DB, dashboards, permissions and plugin inventory. Identify authoritative DB and separate data sources | Connection encryption key and driver versions | None → **add** render saved dashboard against fixture data |
| Hindsight | hindsight | D 1.4.1, pgvector pg18-trixie | Private DB read role, online dump of memory banks, vectors and extensions. Classify other mounted state | Service credentials and provider configuration | 0.8.6 on PG18 restored memories → **repair** qualify schema, vector extension and route, recall a marker |
| Hermes workspaces | — | C profiles ?, D voice bridge 0.1.0 | Read profile state, sessions, drafts and attachments. Checkpoint writers and snapshot each DB. Determine whether bridge has unique state | Per-profile secrets and enrollment | None → **add** open a session and attachment offline without actions |
| Developer work | — | dev, toolchain ? | Local all-ref bundles plus checkpointed untracked, dirty and binary work. Pause edits during checkpoint | Private config and signing identity separately | Synthetic lost-device bundle recovered draft and bytes → **add** enumerate real roots, LFS and submodules, prove an unpushed change |
| Quartz | — | C build ? | Read source, unpublished notes, media, config and lockfile at one commit plus draft checkpoint | Private content access and deploy identity | None → **add** rebuild authored page and attachment offline |
| Client transfers | sftpgo | D 2.8.0-alpine, N shares | Online SQLite backup via read-only config bind. Separately snapshot local payload and scoped N originals with ACLs after transfers settle | Host keys, provider secrets and account mapping | 2.7.5-alpine restored control state only → **repair** missing bind and payload coverage, retrieve client bytes and enforce access |
| Airbyte | — | airbyte, abctl version ? | Identify active installation and persistent volumes first. Drain syncs, export config, connection state, checkpoints and DB | Connector encryption and destination identity | None → **add** restore a connection with correct cursor and no external sync |
| GenBI warehouse | — | D MinIO 2025-10-15, Nessie 0.110.2, Trino 484 | Pause commits. Match object versions, policies, Nessie RocksDB snapshot and catalog refs. Identify external locations | Object encryption keys and catalog credentials | None → **add** query historical table at recorded ref, establish volume before choosing cadence |
| GenBI orchestration | — | D Prefect 3.9.8, PG client 18.7, worker latest | Drain runs, dump server DB and capture deployment code, worker image and schedules at same revision | Block encryption key and pool identities | None → **add** establish actual DB and resume point, recover deployment with schedules off |
| GenBI governance | — | D OpenMetadata and DB image 2.1.2, OpenSearch 3.10.1 | Online native DB dump plus configs and ingestion definitions. Verify index rebuild before excluding it | Encryption, signing and ingestion keys | None → **add** read lineage and permissions, confirm underlying DB version |
| GenBI notebooks | — | D Hub and single-user latest, bases 6.3.0 and Python 3.14.11, PG 18.7-alpine | Save notebooks, pause edits, read home volumes and Hub DB with UID mapping and kernels | Hub encryption and user identity mapping | None → **add** locate all homes, run a saved notebook offline. Do not start stopped stacks for inventory |
| Proxmox and NAS | — | minis, nuc, N and offline kit, versions ? | Online host config exports, guest maps, share layout, ACLs, quotas and independent routing and image inventory. Guest backups remain external | Operator emergency access, storage keys, kit and image digests | Synthetic POSIX file only → **add** prove cold bootstrap, spare capacity and sandbox share ACLs |
| Network and public edge | — | pfSense ?, external DNS and registrar, D/Z cloudflared 2026.12.2, Z nginx 1.31.11-alpine | Online config and zone exports plus routes, proxy config, certificate inventory and tunnel re-enrollment procedure | Independent account recovery, MFA, certificate or reissue authority | None → **add** resolve private test name and reach offline route without relying on live DNS |
| Pi-hole pair | pihole | pihole-vm ?, N 2026.12.0 | Teleporter candidate per resolver plus host overrides. Online reads of config, leases and tables were non-atomic. Pause needs unknown | Even narrow application password allowed unrelated writes | 2026.07.2 single import and re-export → **repair** resolve authority and consistency before proving local answers and rules on both |
| OpenBao | — | openbao 2.7.1 | Confirm storage mode. Use online authorized Raft snapshot for integrated storage, include config and policies | Independent unseal quorum and TLS recovery | None → **add** isolated unseal and canary read without relying on Revaulter |
| Revaulter | — | D 1.0.8 incl. unseal helper | Consistent DB, data, config and enrollment from same cut. Pause mutations if native snapshot insufficient | Original relay identity outside Bao | None → **add** recover enrollment and prove revoked access stays revoked |
| Vaultwarden | vaultwarden | N 1.37.5, C Caddy bridge 2.11.9 | Fixed N export with a writer pause. SQLite, attachments, Sends, keys and config in data root. Rebuild bridge separately | RSA keys, client master password and second-factor recovery | 1.37.1 old capture and isolated note plus attachment. 1.37.5 drill target only → **repair** blocked execution, verify client decryption, file Send and bridge enrollment |
| Bitwarden Lite | — | D 2026.11.3, PG 18.7 | Establish vault ownership. Pause mutations for PG dump and matching file, attachment and key roots | Instance secrets, client and MFA recovery | None → **add** test login and decrypt item with attachment independently of Vaultwarden |
| OneCLI | — | C 3.5.1, gateway 3.5.1-tarkil.1, PG 18.7, nginx 1.31.11-alpine | Online DB dump and gateway configuration at stable revision. Inventory enrollment and lane bindings | Preserve existing CA custody, identify authorized reissue path | None → **add** recover a binding and reject unauthorized access |
| Agent delegation | — | D 3.7.0, nginx 1.31.11-alpine | Consistent state directory, audit, policy, grants and revocations. Pause changes until a supported snapshot is known | Signing identity and current revocation authority | None → **add** prove old grants cannot be resurrected, keep service disabled on doubt |
| Shared PostgreSQL | postgresql | D 18.7 | Dedicated online dump role per permitted scope. Inventory owners, grants, extensions and consumers. Check cross-DB dependencies | Roles and credential reissue, separate app keys | 16.14 transactional restores → **repair** PG18 client and permission proof. Assess log replay only if dump cadence misses budget |
| Homelab Backup | homelab_backup | D and N backend/frontend 0.4.4 | Online SQLite snapshot per instance, preserve schedules, history and source identities. Separate reviewed config | Profile bindings, repository identity and recovery kit | 0.2.1 isolated boots → **repair** rebuild both catalogs with scheduling disabled, reconcile ownership and recover without either |
| Portainer | — | D and N versions ? | Native online config backup if complete, capture stack definitions and endpoint maps. Determine unique edits | Backup password and endpoint recovery | None → **add** recreate benign stack without inheriting live authority |
| MySQL component | mysql | D 8.4.13.1 billing and notes | Scoped logical dump. Verify table engines, grants and DDL exclusion. Coordinate files in owning service | Dump role and owner reconstruction | 8.4.0 empty import, generic consistency unresolved → **defer** generic path, use service-specific proofs above. MariaDB needs separate qualification |
| Audiobookshelf | audiobookshelf | D 3.0.1 | Online SQLite and native metadata via two declared read-only binds. Preserve original books on N separately | User state and library mapping | 2.36.0 old capture and isolated login and library tests → **repair** 3.x schema, metadata and original playback before replacing job |
| Termix | termix | D 26.12.2 | Stable persisted encrypted DB via read-only data bind online. In-memory changes uncertain | Paired state key and user credentials | 2.3.2 login, host and snippet → **defer** missing mount, new format and unsaved-state test |
| Jellyfin | jellyfin | D 12.4 | Native backup directory declared. Bound a config and DB pause if online coherence fails. Media separate | Admin-equivalent API key risk, user state | 10.11.11 single restart → **defer** resolve privilege and whole-config consistency, test user and playback state |
| Bazarr | bazarr | D 1.6.4-beta.7-ls52 | Online native SQLite archive via API and read-only backup directory. Subtitle files separate | API key and provider credentials | 1.5.6-ls349 isolated restart → **defer** missing mount, beta format and provider settings |
| Lidarr | lidarr | D 3.1.6.5079-ls53 | Online native SQLite archive via API and declared read-only manual directory | API key, indexer secrets | 3.1.0.4875-ls38 restored tags → **repair** check image, route and migration, recover artist and tag |
| Radarr | radarr | D 7.0.3.10918-ls331 | Online native SQLite archive via API and declared read-only manual directory | API key, indexer secrets | 6.3.0.10514-ls313 isolated restore → **repair** check route and v7 migration, recover movie and tag |
| Sonarr | sonarr | D 4.0.20.3014-ls329 | Online native SQLite archive via API and declared read-only manual directory | API key, indexer secrets | 4.0.19.2979-ls320 isolated restore → **repair** check route and migration, recover series and tag |
| Prowlarr | prowlarr | D 3.1.0.5799-ls173 | Online native SQLite archive via API and read-only directory | API key, indexer credentials | 2.4.0.5397 develop isolated restore → **defer** missing mount, file permissions and v3 indexer test |
| Readarr | readarr | D rolling | Online native SQLite archive via API and read-only directory | API key, indexer credentials | 0.4.18.2805 pinned restore → **defer** unknown current digest, missing mount and author test |
| Profilarr | profilarr | D 1.1.5 | Online SQLite plus clean all-ref Git bundle at stable revision via two read-only binds | Embedded app credentials | 1.1.5 restored DB and refs → **keep** method, supply missing mounts and verify matching image and repository cleanliness |
| WordPress | wordpress | Retired, no active declaration | Former WP-CLI DB export and site tree. No access or pause planned | No new credentials | 7.0.2 two backups and an isolated restore → **defer permanently**. Keep retired, no job or executor |

## Development base and controls at risk

**Select M0 for development.** Both trees have the same 21 plugin names.
M0 keeps the management pages and scheduling functions and adds archived
history, authenticated roles, mount identity checks and guarded retention.
The alternative of starting at v0.4.4 would require reapplying those repairs.
The V2 lab at `723accc` has a fixture scheduler and no equivalent management
surface. Its billing lab (`723accc:backend/app/plugins/invoiceninja_composite/__init__.py`)
requires two storage domains while its timer (`723accc:backend/app/runtime.py`)
accepts a single synthetic fixture. The pilot must exercise one real billing
recipe against one disposable primary, with no replication dependency.
This decision changes no
branch, database, compatibility policy or running installation.

- Preserve target selection and connection tests, job schedules, enable and
  disable, run now, groups and tags. M0 replaces inline configuration with
  reviewed profile IDs. Old targets need explicit rebinding. Its verifier,
  private ingress and separate monitoring credentials are unproven here.
- Keep maintenance scheduling, policy edits, retention preview, run details,
  failed and partial history and archived targets. M0's database upgrade can
  reject orphans and cannot be reversed by swapping images. Never test it
  against the working catalog. Keep old jobs and history on their own hosts.
- Preserve recovery discovery without the management DB. M0 removed web
  restore. Offline retrieval must replace the operator's ability to find and
  recover a point, including when the UI is down. No production restore.
- M0 still executes scheduled and manual runs inside the backend. Move both
  through **one local worker** using the existing SQLite job state, with the
  web process restricted to control requests and reports. Resolve profiles,
  test connectivity and open storage only on the worker. Prove that a stopped
  UI leaves jobs running and a lost Docker host raises an external alert.
  If the host outage exceeds a source's budget, keep that source's sole
  existing schedule local. No synchronized schedule copies.

### Smallest safe host changes

D's declared backend runs as root, mounts the NAS destination, local DB,
Jellyfin exports and five read-only source binds, and joins the default and
Standard Notes networks. N's backend mounts the Docker socket. Neither setup
demonstrates safe worker permissions. The M0 profile filter excludes Gitea,
Vaultwarden and WordPress. Removing the filter would expose host operations.

Keep the filter. Reuse Gitea dump validation and Vaultwarden snapshot and
attachment validation. Confine only the necessary host actions to a fixed
one-shot export on the owning host. For D invoke locally. For N try a
restricted pull with a pinned host identity. Bind each action to the intended
container, version and data roots. No caller commands, paths, general socket
or repository key on the remote end. Check whether a complete native export
can avoid stopping writers first. For a writer pause, arrange local timed resumption
before stopping, verify readiness even after disconnect and alert on failure.
A missing end, wrong source, failed resume or partial stream cannot earn a
clean run. Reconcile uncertain publication before retry. No standing agent.

For Z, verify an approved inbound route from D separately from logging.
Run the PG18 dump on Z and stream it back. Speakr needs its own consistent
file cut. No repository access or durable archive on Z. Routes, storage ACLs,
writer sets, pause permission and outage tolerances are unknown.

## Storage decision for the pilot

**Use one encrypted restic primary.** Its existing adapter, retained-key
exercise and [disconnected reader](024-v2/evidence.md#disconnected-kit)
give a tested route from a snapshot to usable billing data. In two earlier
lab runs the writer paused for 3.28 and 3.55 seconds. Restart checks finished
in 51.44 and 50.08 seconds with images already loaded. Provisioning, retrieval
off site and human recovery time are unknown.

[Public-key encrypted files](https://github.com/FiloSottile/age#usage) give
a simple per-export recovery unit. A writer holding only the recipient can
reread ciphertext but cannot decrypt and check the published contents.
That would require a separate key holder for verification or putting the
identity online. Each full export costs another full file and the reader,
source binding and expiry logic would need fresh proof. Restic trades that
simplicity for reuse of unchanged data and immediate decrypted readback.
The worker can read history in its repository. This exposure matters even
when deletion is denied. Assume **zero savings** for capacity planning,
especially with compressed exports.

The billing scenario at `723accc:plans/024-v2/phase-2.md` models a 15-minute interval.
At 96 points/day and 30 days, one service produces 2,880 points. At 128 MiB
per point that is **360 GiB** of logical payload before overhead, or 45 GiB
at 16 MiB. The 64 MiB SQL check and 128 MiB extraction cap are lab limits,
not observations or safe production sizing. Unknowns include actual sizes,
growth, churn, compression, NAS quota and latency, staging space, bandwidth,
retention duration and the largest package, recording and warehouse object.

**Read cost measured locally.** Using the pinned restic 0.16.4 and a disposable
repository, one snapshot took one listing and one manifest read in 1.62 s.
Three took one listing and three reads in 3.89 s. Full scans took one listing
plus five reads in 6.37 s and one plus fifteen in 16.61 s respectively.
These are adapter calls for a two-file fixture with sidecars, not physical I/O
counts or NAS timings. The current runner (`723accc:backend/app/runtime.py`)
requests a full scan after success. At 2,880 similar points that scan alone
would request 14,400 reads each time. Publication lookup (`723accc:backend/app/catalog.py`)
also scans metadata. Measure both paths. Verify the exact new snapshot on
each run, reconcile uncertain writes and report older verification dates
honestly. Keep full checks off the frequent capture path. Never mark the
whole inventory current after checking one point.

**Separate write and deletion authority.** The worker needs read and append
access, with storage enforcing denial of overwrite and deletion of backup
objects. The lab adapter (`723accc:backend/app/services/restic.py`) accepts local
paths and loopback REST. Neither proves NAS enforcement. Test actual lock handling. A writable NAS mount and a second
password do not establish this boundary. Capability is unknown. Only the
operator's separate maintenance identity may forget or prune. No such
credential on a worker, helper or console. No automated expiry in the pilot.
See [restic's append-only guidance](https://restic.readthedocs.io/en/v0.16.4/060_forget.html#security-considerations-in-append-only-mode).

**Retention audit.** M0's `backend/app/services/retention.py` validates a
local file, sidecar, digest and source before file expiry. It cannot validate
an encrypted member through that file path or safely unlink shared packs.
Reuse policy selection and preview semantics only. Bind preview to repository,
source, verified manifest and exact snapshot IDs. Hold on stale or incomplete
evidence, conflicts, pending deletion or missing keys. Preserve holds, two
newest verified generations and latest restore proof. Before any future
expiry, recheck survivors and simulate interruption between forget and prune
in an isolated repository. Reconcile and restore the survivors. No deletion
behavior is qualified by this audit.

**Offline custody is unverified.** The intended recovery owner is the homelab
operator. No alternate custodian is established. Outside D, N, the online
vault and this app, the operator needs an accessible repository recovery key
for every retained repository, repository ID, reader and images, trusted
manifest references and a mapping of each cut to its application key versions.
Keep old app keys through their last dependent point. Verify old and new
points with the replacement recovery credential before retiring an old one.
Client passwords, MFA recovery and authorized unseal shares must remain
independently recoverable under their existing custody rules. A missing key
blocks that point. The operator owns second-location copies and site-loss
alerts. No copy engine is part of this plan.

## Verification

The inventory matched 192 names with no additions or removals, including
all names in the earlier private inventory. That inventory counted 22 work
instances in 20 scopes and 24 foundation instances in 12 scopes. The changes
were in Bitwarden (2), Prefect (1), Firefly (3), shared PG (2), billing (2),
Metabase (1) and Monica (3). The plugin and path check passed for 44 rows
and 21 unique names in each tree. `git diff --cached --check` passed.
The Standards review corrected pause terminology, plan status and commit
format. The Spec review added the Paperless queue and converters, Pi-hole
authority and consistency gaps and the retired WordPress drill.
Only disposable local data was written during the measurement. No
application changes, full suites, image drills or live checks in this audit.

<details>
<summary>Reproduce from the repository root at abf2787 with the audit files present</summary>

The Git checks need a sibling homelab-infra checkout with both revisions.
The measurement uses the local binary matching the adapter's SHA-256 pin.
Each block starts at the repository root.

```sh
git diff --stat eea3d13 078d970 -- backend/app/plugins frontend/src/pages backend/app/api
git show 078d970:docs/PLUGIN_COMPATIBILITY.md
git show 078d970:docs/RECOVERY.md | sed -n '366,399p'
git show 078d970:docs/ACCESS.md
git show 078d970:backend/app/core/profiles.py
git show 078d970:backend/app/services/retention.py
backend/.venv/bin/python - <<'PY'
from pathlib import Path
from subprocess import check_output
import re
doc=Path('plans/025-audit.md').read_text()
rows=[line.split('|')[1:-1] for line in doc.splitlines() if line.startswith('| ')][2:]
assert all(len(row)==6 and all(x.strip() for x in row) for row in rows)
plugins={row[1].strip() for row in rows}-{'—'}
for ref in ['eea3d13','078d970']:
    tree=check_output(['git','ls-tree','-d','--name-only',ref+':backend/app/plugins'],text=True)
    assert set(tree.splitlines())==plugins and len(plugins)==21
for name in ['025-audit.md','025-homelab-backup.md','README.md']:
    for link in re.findall(r'\]\(([^)#]+)',Path('plans',name).read_text()):
        if '://' not in link:
            assert Path('plans',link).exists(),link
print(len(rows),'rows,',len(plugins),'plugins, local paths OK')
PY
```

```sh
cd backend && .venv/bin/python - <<'PY'
from app.compose_inventory import parse
from subprocess import check_output
def inventory(ref):
    def git(*args):
        return check_output(['git','-C','../../homelab-infra',*args])
    tree=ref+':docker.compose'
    files={p:git('show',tree+'/'+p) for p in git('ls-tree','-r','--name-only',tree).decode().splitlines() if p.endswith('.yaml')}
    return {k:v for p in files if '/' not in p for k,v in parse(p[:-5],p,files).items()}
previous, current = map(inventory, ['f9348c08', '5e19c473'])
print(len(previous), len(current), sorted(previous.keys() ^ current.keys()))
print(sorted(k for k in previous.keys() & current.keys() if previous[k] != current[k]))
PY
```

```sh
cd backend && .venv/bin/python - <<'PY'
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from secrets import token_hex
from time import monotonic
from unittest.mock import patch
from app.domain import fixture_plan
from app.catalog import Binding, Catalog
from app.pipeline import capture_fixture
from app.services.restic import Store
with TemporaryDirectory() as tmp:
    base = Path(tmp)
    key = base/'key'
    key.touch(mode=0o600)
    key.write_text(token_hex(32)+'\n')
    store = Store.initialize(base/'repo',key,Path('/tmp/hb-tools/usr/bin/restic'))
    plan = fixture_plan(required_domains=('primary',))
    cat = Catalog(plan, Binding.for_plan(plan,'primary',store.repository_id), store)
    scratch = base/'scratch'
    scratch.mkdir(mode=0o700)
    marker = uuid4()
    (scratch/'.hb-scratch-id').write_text(str(marker))
    for n in range(1,4):
        now = datetime(2026,1,1,tzinfo=timezone.utc)+timedelta(hours=n)
        with capture_fixture(plan,scratch,marker,uuid4(),bytes([n])*65536,lambda:now) as (root,m):
            store.commit(root)
        if n == 2: continue
        for full in (False,True):
            with patch.object(Store,'read',autospec=True,side_effect=Store.read) as reads, patch.object(Store,'snapshots',autospec=True,side_effect=Store.snapshots) as lists:
                t = monotonic()
                result = cat.scan(full=full)
                assert len(result.points)==n and all(p.readable is (True if full else None) for p in result.points)
                print(n, full, lists.call_count, reads.call_count, round(monotonic()-t,2), [c.args[2] for c in reads.call_args_list],flush=True)
PY
```

</details>
