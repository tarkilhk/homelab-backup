# Plan 025 · Work recovery lab

[Milestone 5](025-homelab-backup.md#milestone-5--work-recovery) · [Inventory at 5e19c473](025-audit.md)
· [Service requirements](024-v2/rollout.md#m4--work-first)

**Keep every current schedule and Proxmox backup running.** These exercises
use synthetic data, new credentials and local image IDs. They establish no
fact about the last backup of any real instance. No live action is part of
this procedure.

## What the tests exercise

[The drill](../backend/tests/integration/test_work_drill.py) uses two
independent rounds per scope. Each starts with a fresh catalog, source,
application key, repository password and encrypted restic repository.
The reviewed image IDs determine the software fingerprint. Each source has
its own UUID. A trusted lab function supplies the export directly to the
worker. [M4](025-homelab-backup.md#milestone-4--remote-capture-in-isolation)
tested SSH interruption and cooperative writer recovery separately. The
application fixtures do not grant a worker access to real hosts.

The source containers and volumes disappear before publication. The worker
requires an exact manifest, sidecar and byte readback. Then the test removes
the catalog and scratch and reopens the selected snapshot with the offline
key, repository ID, source, snapshot and digest. It rejects the wrong
source ID and a substituted destination. Only a fresh in-memory catalog
can dispatch recovery through [RestoreService](../backend/tests/restore_lab.py).
The seven fixtures run on a disconnected rootless daemon. Each stack has
private loopback networking, disposable volumes, no host binds and no
published ports. The test Docker client stays outside the application.

The console recognises source-bound encrypted receipts, marks current
availability unknown and filters attempts by source and software identity.
Changing the binding cannot carry over the previous success or failure count.
A web job containing a pull target cannot claim it. The source-specific
scripts below are test fixtures. The app does not install these schedules,
add a web plugin or assume that a production pause is safe.

| Instance | Cut and recovery assertion | What still blocks real use |
| --- | --- | --- |
| [DMZ Cal.com](../backend/tests/integration/work_calcom.py) | 6.2.0, PG 18.7. Online SELECT-only dump. Reopen event and booking pages after restart and decrypt an inert calendar credential. | Confirm DB and integration inventory, exact key versions, route and read-only credentials on the intended instance. External providers stay disabled. |
| [Docker Gitea](../backend/tests/integration/work_gitea.py) | 28.5.0 SQLite, stopped fixture. Verify private issue access, clone, LFS bytes, release asset, hook, SSH and app key fingerprints and registry manifest and blob by digest. | Establish actual DB engine, additional stores, signing identity, hooks and pause limits. A small OCI config with no layers cannot establish registry completeness. |
| [NAS Gitea](../backend/tests/integration/work_gitea.py) | Same release with its own UUID, key, NAS-specific content, package volume and repository. A bundle clone supplies an offline page before Gitea starts. | Identify NAS-only changes versus mirrors. Confirm DB, share ACLs, mount paths, approved pull and restart behavior separately. |
| [Standard Notes](../backend/tests/integration/work_standard_notes.py) | Server b67de1ce and MySQL 8.4.13.1. Run auth, sync and revision migrations. Stop the isolated writer. Read the restored account parameters, encrypted items and upload through server code. Decrypt the note and linked file with a [Protocol 004 client](../backend/tests/integration/standard_notes_client.cjs). | Uses the server data layer and a synthetic account with login disabled. Web dae356fc, normal sign-in, MFA, sync API, Redis and LocalStack backlog are untested. Establish queue state, client recovery and pause authority. |
| [Paperless](../backend/tests/integration/work_paperless.py) | 3.6.3 with lab PG 18.7. No source HTTP intake, inbox or workers. Native export and import, CRC and content checks. Search by body word as owner and hash the downloaded original after restart. | Confirm actual DB, pending consume files, queue and Redis state, OCR, converters and exporter access. The test uses a local cache and loopback Django server. |
| [Monica](../backend/tests/integration/work_monica.py) | 4.1.2 with MariaDB 12.3.4. Stop the only app writer. Capture native SQL and storage. Authenticate through the application and check owner, contact, activity, date and attachment after restart. | Qualify actual app and cron writers, queues, storage ownership and original APP_KEY. This uses application services without browser login. |
| [DMZ Speakr](../backend/tests/integration/work_speakr.py) | 0.12.17-lite. Stop the writer and capture instance and uploads. Use an authenticated API read for transcript and WAV, check original hash, signing secret and pending session and chunk. | Synthetic transcript, no transcription provider or resumed upload. Confirm actual session drain, any external media, restart and route. GPU leases are excluded. |

## Recorded work exercises

**14 of 14 passed.** The two rounds for each scope used independent
synthetic sources. Times are wall seconds on shared lab hardware.
Capture includes fixture setup through publication, readback and catalog
removal. Recovery includes opening the detached repository, refusal tests,
application assertions and cleanup. Image preparation and initial repository
creation are excluded. Neither duration measures a production pause.

| Scope | Round | Source cut UTC | Payload bytes | Capture (s) | Recovery (s) | Snapshot prefix |
| --- | ---: | --- | ---: | ---: | ---: | --- |
| calcom | 1 | 2026-12-29 21:39:14 | 591,810 | 69.14 | 72.65 | `d1ba775cbc6f` |
| calcom | 2 | 2026-12-29 21:41:30 | 591,799 | 59.32 | 65.42 | `0ad312197d9a` |
| gitea-docker | 1 | 2026-12-29 21:43:40 | 2,437,632 | 60.02 | 29.06 | `ed43af36e8f7` |
| gitea-docker | 2 | 2026-12-29 21:45:07 | 2,437,632 | 55.58 | 27.22 | `796088ee15ab` |
| gitea-nas | 1 | 2026-12-29 21:46:17 | 2,437,120 | 37.12 | 26.20 | `f8750c5b06e4` |
| gitea-nas | 2 | 2026-12-29 21:47:26 | 2,437,632 | 42.98 | 25.68 | `e9d0665e7934` |
| standard_notes | 1 | 2026-12-29 21:42:29 | 61,440 | 109.96 | 58.81 | `6f933b30ce7b` |
| standard_notes | 2 | 2026-12-29 21:44:58 | 61,440 | 88.45 | 53.15 | `7089a0ce9ee3` |
| paperless | 1 | 2026-12-29 21:46:40 | 8,078 | 50.77 | 85.73 | `a6c8528a3b45` |
| paperless | 2 | 2026-12-29 21:48:59 | 8,081 | 51.24 | 77.23 | `52d39995a203` |
| monica | 1 | 2026-12-29 21:40:10 | 32,461 | 127.35 | 41.36 | `dffd80c611e7` |
| monica | 2 | 2026-12-29 21:43:38 | 32,439 | 161.52 | 62.57 | `641b3118fc56` |
| speakr | 1 | 2026-12-29 21:45:26 | 2,191,360 | 40.33 | 33.74 | `45680378455d` |
| speakr | 2 | 2026-12-29 21:46:35 | 2,191,360 | 34.07 | 36.74 | `99cd2d9fe9e1` |

## Rollback and coverage boundaries

1. Keep the existing owner for each source. Inventory the actual job, last
   successful point, expected interval, overlap, software digest and keys
   privately before any separately authorised change. A declaration or lab
   UUID cannot identify a real capture.
2. Require matching-version recovery evidence, a verified capture from the
   intended source and a measured outage budget. Deploy a replacement
   disabled through the established release process only if authorised.
   Drain and fence the prior schedule before allowing the replacement to
   claim the next interval. Verify the scheduled point, cut, storage
   readback and alerts. Central loss stops pulls.
3. On failure, fence the new owner, confirm writers resumed, reconcile
   uncertain publication and suspend deletion. Under separate rollout
   authority, return the previous schedule to its original release and
   media only when exclusive ownership is certain. Keep both histories.
   Leave ambiguous ownership stopped and alert the operator.
4. Preserve [Vaultwarden and Audiobookshelf history](007-coverage-ledger.md).
   The recorded 1.37.1 and 2.36.0 checks cannot qualify 1.37.5 and 3.0.1.
   Keep the former vault and attachment evidence, verify Sends and client
   recovery, and retain audiobook originals separately from metadata.
   No replacement, import shim or expiry was enabled.

## Remaining inventory

The [audit](025-audit.md#what-the-audit-covers) records the owner location,
version, keys and proposed next check for all 20 work scopes and 12
foundations. This milestone targets the seven instances above. Billing has
its own exact drill. The site sample exercises a committed static release,
leaving the real Astro source, assets, lockfile and full build unqualified.

| Other work | Remaining evidence and next isolated check |
| --- | --- |
| Metabase and Hindsight | Establish DB and extension inventory. Render a saved dashboard and recall a memory on the declared versions. |
| Hermes, developer work and Quartz | Identify unique writable roots and unpublished changes. Recover a session attachment, unpushed binary and unpublished page without external actions. |
| Client transfers | Include uploaded bytes and ACLs as well as SFTPGo state. Test an allowed and denied read. |
| Airbyte | Confirm installation and checkpoint locations from private declarations. Restore a cursor without starting sync. |
| GenBI warehouse and orchestration | Match object versions to a catalog reference. Query a historical table and recover a deployment with schedules off. |
| GenBI governance and notebooks | Reconcile lineage, permissions, notebook homes and kernels. Read lineage and execute a saved notebook offline. |

Bootstrap access, independent operator keys and older key versions, storage
permissions, monitoring outside Docker, controller catalogs and external
recovery identities remain dependencies. The lab supplies its own. No
work recovery time here includes rebuilding those foundations or obtaining
images after site loss. Secondary copying remains an operator responsibility.

## Reproduce in a scratch environment

Use Linux amd64 and a local, disposable development image cache. Use
`backend/.venv` for Python. Prepare an empty, disconnected, rootless lab
as in [the billing drill](025-homelab-backup.md#disconnected-drill). No
image from the lab may use a production network or volume. From the repo
root, `d` below denotes the private lab directory with its own socket.
Keep the development socket separate. The local development image cache
was used for downloads only in this exercise. The billing reader build
uses that cache separately.

The exact image set came from `docker buildx imagetools inspect` on the
[declared tags](025-audit.md) and the Standard Notes server digest. Each
module pins the resulting index IDs. This replays the preparation with
those IDs. The test verifies the ID of every created container.

```sh
set -euo pipefail
repo=$PWD
dev="unix:///run/user/$(id -u)/docker.sock"
lab="unix://$d/docker.sock"
docker --host "$lab" info --format '{{.Images}} {{.Containers}} {{json .SecurityOptions}}'
# Expect zero images, zero containers and name=rootless.
while read -r image; do
  docker --host "$dev" pull --platform linux/amd64 "$image"
  docker --host "$dev" image save "$image" | docker --host "$lab" image load
  docker --host "$lab" image inspect "${image##*@}" --format '{{.Id}} {{.Architecture}}'
done <<'IMAGES'
calcom/cal.com@sha256:ace3bb1219fb7306585ab9f4d94d41af7ee064c343db0498173436bbe857bd49
gitea/gitea@sha256:619803f3608fee9d3689e7747343f09ca341230a0c32122740802609b097fa3d
learnedmachine/speakr@sha256:d67168522355a7991c4b7b632246a214acace0dc352a74164d6eb7bf0e0487a5
monica@sha256:65095821c17843a0af17ddc9d6594084b15d824ca5bc1409037c9ccccb8e8318
mariadb@sha256:b34e1f2b9d369e43e98f3345357ad009bbbe05ccba97c83f1ee616b6f614d021
postgres@sha256:6ffe8a1f493d046f17c6ba72238347d9b9c63bf90d1dd385ecee394942eaf8bc
ghcr.io/paperless-ngx/paperless-ngx@sha256:51992fd0d2b070a52c55b389025ee13d80991f05828f3c07b360e15d6a58b517
standardnotes/server@sha256:b67de1ce3dd17a39a159371c7b177c593776e988faa52d0b725caac86fd87dbf
mysql@sha256:40cbe63f35f4ebcf8261d4bf3eceabce8a7d0043fef38b36315206a0c91a60ea
nginx@sha256:144b24fd704def7924df78fac0fc838b95c576bdf332d36884b285eca2a010ad
IMAGES

# Build the disposable client outside the application. The drill checks
# the resulting digest before sending any synthetic recovery inputs.
mkdir "$d/client-fresh"
cp backend/tests/integration/standard_notes_client.cjs "$d/client-fresh/client.cjs"
cd "$d/client-fresh"
npm install --ignore-scripts --no-audit --no-fund --save-exact @standardnotes/snjs@2.212.11 @standardnotes/sncrypto-web@1.14.11 libsodium-wrappers-sumo@0.7.15 uuid@8.3.2
"$repo/frontend/node_modules/.bin/esbuild" client.cjs --bundle --platform=node --alias:libsodium-wrappers=libsodium-wrappers-sumo --outfile=client.bundle.cjs
sha256sum client.bundle.cjs
export HB_SN_CLIENT=$PWD/client.bundle.cjs
cd "$repo/backend"
export DOCKER_HOST="$lab" RUN_WORK_DRILL=1
export HB_RESTIC_BINARY=/tmp/hb-tools/usr/bin/restic
.venv/bin/pytest -x -q --tb=short -s tests/integration/test_work_drill.py
```

The client used esbuild 0.25.8 and produced SHA-256
`5acfff1757c3b3ffdcf4b1e3334c1d6a8323b5b212dd06a8d742db799ba5bc17`
twice from independent installs. The libraries declare an older Node
engine. npm warned during preparation on Node 22.18.0. The client ran on
the Standard Notes image's Node 20.10.0. The extended libsodium distribution
provides password derivation. The encrypted database item prefix provides
the client protocol version. A separate probe failed to decrypt without
that field, then succeeded with it and rejected a different password.
No npm dependencies were added to the product. The current web client
and a real account have no proof here.

The recorded run split the pytest command into disjoint groups using
`--basetemp="$d/drill-$group" -o cache_dir="$d/cache-$group" -k "$selection"`
for each group. The filters were `monica or speakr`, `calcom or gitea` and
`standard_notes or paperless`. The test starts from an empty repository
for each round. Two samples establish repeatability. They do not measure
in-place upgrades or the cost of large histories.

### Retained generations

File-policy tests exercise holds, two surviving generations, restore proof,
changed evidence and failed unlink recovery. The encrypted worker exposes
no deletion operation. In a separate one-off experiment using only a
temporary repository, an operator process explicitly selected one surplus
snapshot from five. It closed and reopened the repository between forget
and prune, then checked that the held point, designated proof and two newest
points all restored to the expected bytes. **4/4 before forget, 4/4 after
forget and 4/4 after prune.** This tests the interruption boundary between
commands. There is no automatic restic policy or proof of production ACLs.
It does not simulate power loss during a pack rewrite.

<details>
<summary>Exact disposable retention experiment, from backend</summary>

```sh
HB_RESTIC_BINARY=/tmp/hb-tools/usr/bin/restic .venv/bin/python - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import os, secrets, subprocess, io
from app.primary.exporter import Source, send_export
from app.primary.reader import read_export
from app.primary.restic import Store
from tests.test_remote_pull import make_pull

with TemporaryDirectory() as folder:
    root = Path(folder)
    repo, key = root / "repo", root / "key"
    key.touch(mode=0o600)
    key.write_text(secrets.token_hex(32))
    binary = Path(os.environ["HB_RESTIC_BINARY"])
    store = Store.initialize(repo, key, binary)
    source = Source(service="calcom", version="retention-fixture", source_id=uuid4())
    class Fixture:
        def receive(self, capture):
            out = io.BytesIO()
            send_export(source, str(capture), lambda: marker, out, control=None)
            return out.getvalue()
    worker = make_pull(root, store, source, Fixture())
    expected = {}
    for marker in (b"held", b"surplus", b"restore-proof", b"recent-1", b"recent-2"):
        sid, manifest = worker.tick()
        expected[sid] = (manifest.digest, marker)
    worker.engine.dispose()
    assert len(expected) == 5 and set(expected) == set(store.snapshots())
    held, surplus, proof, recent1, recent2 = expected
    protected = {held, proof, recent1, recent2}
    assert set(expected) - protected == {surplus}
    for sid in protected:
        digest, marker = expected[sid]
        assert read_export(store, source, sid, digest) == marker
    def maintenance(*args):
        store.check_identity()
        subprocess.run([binary, "--no-cache", "-q", "-r", "local:" + str(repo),
                        "-p", key, *args], check=True, capture_output=True, env={}, timeout=90)
    maintenance("forget", surplus)
    # Lose all process state about the outcome before any prune.
    for phase in ("interrupted", "reconciled"):
        store = Store(repo, key, store.repository_id, binary)
        assert set(store.snapshots()) == protected
        if phase == "reconciled":
            maintenance("prune")
            assert set(store.snapshots()) == protected
        for sid in protected:
            digest, marker = expected[sid]
            assert read_export(store, source, sid, digest) == marker
        print(phase, "4/4 survivors verified", flush=True)
PY
```

</details>
