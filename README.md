# Homelab Backup

Pluggable backup orchestrator for homelab services. Define targets (Pi-hole, databases, apps), schedule jobs, and store artifacts in a consistent directory layout on your NAS or local disk.

## Features
- FastAPI backend with SQLite persistence and APScheduler
- Pluggable architecture: add new backup plugins easily
- React/Vite frontend for managing targets, jobs, and runs
- Maintenance job scheduling and execution history tracking
- Verified retention with a preview, two-generation minimum and deletion journal
- Dashboard protection summary and matching target-level Prometheus metrics

## Deployment with Docker Compose

The [Compose stack](deploy/docker-compose.yml) expects one authenticated
HTTPS origin, a separate login and session verification service, and a
private network for the API. See [application access](docs/ACCESS.md) for
the required identity headers, CSRF cookies, source file format, monitoring
token and plugin privilege limits. The stack alone cannot issue a session.

1. Prepare persistent local SQLite storage and a mounted backup store.
   Both host directories must exist and be writable by the backend user.
   Verify the intended repository is mounted. Back up the SQLite database
   consistently before an upgrade. Read the
   [migration limits](docs/RECOVERY.md#sqlite-application-database).
2. Populate `deploy/.env` from [the sample](deploy/.env.sample). Set
   `HB_PUBLIC_ORIGIN`, `HB_SESSION_URL`, `HB_REPOSITORY_ID`,
   `HB_STORAGE_DIR` and `HB_DATABASE_DIR`. Provide paths for the read-only files. Keep their contents outside Git and the environment
   file. Use dedicated service credentials in the source profiles.
   Provision a regular `.hb-repository-id` file **on the intended mounted
   storage** matching `HB_REPOSITORY_ID`. Keep a separate JSON array of
   expected slugs at `HB_EXPECTED_TARGETS_PATH`, such as `["billing-lab"]`.
   Never initialize an empty backup path to clear a missing-mount alarm.
3. Connect the TLS ingress to the frontend on `127.0.0.1:8081`. Keep backend
   port 8080 private to the bridge. Use the authenticated origin for the
   UI and `/api/docs`. Private monitoring uses the backend's `/metrics` with
   a separate bearer token.
4. Use matching backend and frontend images for the same revision. The
   sample references mutable tags. Pin the intended images before deployment.
   From the repository root, validate the Compose inputs without printing
   rendered configuration.

```sh
docker compose --env-file deploy/.env -f deploy/docker-compose.yml config --quiet
```

A valid Compose file does not establish that the session verifier, storage
mount or service credentials are working. The backend stores its catalog
under `/app/db` and publishes artifacts under
`/backups/<target-slug>/<YYYY-MM-DD>/`. The web process must never receive
the Docker socket. **Gitea, Vaultwarden and WordPress captures are disabled**
in this process. Keep independent protection in place for these services.

## Basic usage

1. An infrastructure administrator adds an approved source to the profile
   file. An operator opens **Targets → Add Target** and selects its ID.
2. Use **Test connection** to check connectivity. Save the target. Rebind
   existing **Unbound** targets explicitly. Embedded credentials cannot
   authorize a capture.
3. Create a job for a tag attached to the target. Check the schedule and
   inspect the resulting run, artifact and matching recovery sidecar.
4. Prove recovery using an isolated local drill with synthetic data.
   Production restores are forbidden.

The Dashboard shows schedule coverage, latest attempt, latest validated backup and
artifact age, next run, consecutive failures, and any current protection gap for
every target. The same facts are available from `/api/v1/protection/targets` and
as Prometheus metrics at `/metrics`. See [docs/PROTECTION.md](docs/PROTECTION.md)
for the exact semantics and metric names.

## Backup safety and recovery

Backup success means that a plugin produced a unique, non-empty artifact and that
Homelab Backup atomically published both the artifact and its required
`<artifact>.meta.json` recovery sidecar. A successful run alone cannot prove
application recovery. Replicate the artifact tree, its sidecars and the
separate recovery prerequisites. Never assume another failure domain is
covered by a second file on the same storage.

**Expiry is conservative.** Options previews the same rules used by the
scheduler. Manual apply requires a single-use preview valid for five minutes
in the current server process. A changed decision requires a new preview.
Every covering schedule must be current and have a valid policy. Keep the
two newest distinct generations, the most recent restore-proven point,
explicit holds and anything required by any covering policy. Missing
ownership or generation evidence, active readers, failed or overdue
captures and file or sidecar inconsistencies block removal. A blocked
store can fill up. Investigate the reason and provision capacity.
Do not weaken the recovery floor to clear an alert.

Archiving a target or job preserves history and prevents new execution.
Archived target names and slugs stay reserved. A failed removal leaves
a durable intent. The next cleanup reconciles the old intent separately
before a later decision can authorize further expiry. Run one backend
process per SQLite database and repository. The scheduler, operation
locks and preview receipts share that process.

The production API and UI have no restore action. The
[test-only lab](backend/tests/restore_lab.py) exercises plugin-specific
workflows with an in-memory catalog and a disposable destination. Read
[the recovery guide](docs/RECOVERY.md) for version constraints and gaps.
For example, Invoice Ninja 5.13.31 can recover invoice records while missing
document bytes. An API export alone provides partial recovery evidence.

SQLite files and backup artifacts are runtime data and must never be committed.
CI scans the checked-out tree for secrets, and repository tests reject tracked
database/backup files. This does not remove sensitive data from old Git history or
rotate credentials; operators must handle those actions separately when needed.

## Plugins
The system supports adding new plugins to back up different services. See `ADDING_PLUGINS.md` for the canonical contract and a complete, step-by-step guide.

## Project structure
- `backend/`: FastAPI app, APScheduler, SQLite via SQLAlchemy
- `frontend/`: React + Vite UI
- `deploy/`: `docker-compose.yml` for local/NAS deployment
- `docs/`: access controls, protection semantics and recovery prerequisites

## Versions and releases

The root [`VERSION`](VERSION) file is the canonical application version. Its
SemVer value is mirrored in the backend and frontend package manifests, exposed
by the backend OpenAPI document, and checked by CI together with the current
entry in [`CHANGELOG.md`](CHANGELOG.md).

Every push to `main` publishes the mutable `backend-latest` and
`frontend-latest` images plus commit-specific `backend-sha-<shortsha>` and
`frontend-sha-<shortsha>` images. Pushing a matching `vX.Y.Z` Git tag publishes
only the immutable `backend-vX.Y.Z` and `frontend-vX.Y.Z` release image tags.
See [`CONTRIBUTING.md`](CONTRIBUTING.md) for the release checklist.

## License
GPL-3.0-or-later (see `LICENSE`).
