# Plan 024 execution evidence

## M0 · Safety repairs verified on local fixtures

Local synthetic fixtures only. Starting source b3ad8c0, inventory baseline
f9348c08. No live backups inspected or deployment performed. Run pytest from
backend and Vitest from frontend unless otherwise indicated.

### M0.1a · Expiry suspension

- `.venv/bin/python -m pytest -q tests/test_services/test_retention_service.py -k 'suspend_cleanup or group_removal' tests/test_api/test_settings_api.py::TestRetentionRun --tb=line` exposed nine failures including loss via group/tag cascade. `.venv/bin/python -m pytest -q tests/test_api/test_settings_api.py -k retention --tb=line` exposed four.
- `.venv/bin/python -m pytest -q tests/test_services/test_retention_service.py tests/test_api/test_settings_api.py tests/test_services/test_groups_service.py tests/test_api/test_maintenance_api.py --tb=short` passed 54.
- `.venv/bin/python -m pytest -q tests/test_core/test_scheduler_execution.py::test_scheduler_respects_retention_suspension --tb=short` failed three cases. `.venv/bin/python -m pytest -q tests/test_core/test_scheduler_maintenance.py::test_nightly_cleanup_never_bypasses_maintenance_job --tb=short` failed two. `.venv/bin/python -m pytest -q tests/test_core/test_scheduler_{execution,maintenance}.py --tb=short` passed 18.
- `npm test -- --run src/pages/tests/Options.test.tsx -t 'warns that cleanup'` failed first. `npm test -- --run src/pages/tests/Options.test.tsx` passed both.
- Exported the staged tree with `git checkout-index --prefix="$temp/" -a`. From its backend, `"$root/backend/.venv/bin/python" -m pytest -q tests/test_{services,api}/test_{jobs,targets}_*.py --tb=line` passed 41 in 3.32 s. Job and target history stays attached. Cleanup now trades disk growth for safety until M0.1c.

### M0.2a and entry controls for M0.2b

Implemented entry controls before reopening cleanup to avoid an unauthenticated
apply path. Only signed-in operators can probe approved source profiles.
Production has no restore dispatcher. Deployment still requires an external
session verifier, separate tokens and source provisioning.

- `.venv/bin/python -m pytest -q tests/test_api/test_profile_privacy.py --tb=line` first failed both cases. Three additional regressions exposed maintenance diagnostics, unauthenticated access and a write during GET. `.venv/bin/python -m pytest -q tests/test_api/test_profile_privacy.py tests/test_access.py tests/test_api/test_{settings,maintenance}_api.py --tb=line` passed 47.
- `.venv/bin/python -m pytest -q tests/test_plugin_schema_privacy.py --tb=line` failed 13 before classification. `.venv/bin/python -m pytest -q tests/test_api/test_restores_api.py tests/test_services/test_restores_service.py $(rg -l 'from restore_lab import RestoreService' tests/plugins) -k 'restore_service or restores_service or restores_api' --tb=short` passed 34. `.venv/bin/python -m pytest --collect-only -q $(rg -l 'from restore_lab import RestoreService' tests/integration) --tb=short` collected 17 without running images.
- In a second staged export, `"$root/backend/.venv/bin/python" -m pytest -q tests/test_access.py tests/test_plugin_schema_privacy.py tests/test_core/test_capture_logging.py tests/test_api/test_{profile_privacy,targets_api,plugins_api,restores_api,runs_api,jobs_api,settings_api,maintenance_api}.py tests/test_services/test_restores_service.py tests/test_core/test_scheduler_execution.py --tb=line` passed 144 in 7.78 s.
- `npm test -- --run src/pages/tests/{Restore,Runs,Jobs,Tags,Groups,Targets}.test.tsx` passed 30. `npm test -- --run src/api/client.test.ts src/components/SessionBoundary.test.tsx src/pages/tests/{Jobs,Targets,Options}.test.tsx` passed 25 including expiry without request replay.
- From the root `docker compose -f deploy/docker-compose.yml --env-file deploy/.env.sample config --no-env-resolution -q` passed. `sed -e 's#${HB_SESSION_URL}#http://127.0.0.1:8090/check#g' -e 's#${BACKEND_ORIGIN}#http://127.0.0.1:8080#g' frontend/nginx.conf | docker run --rm -i --network none --entrypoint sh nginx:alpine -c 'cat >/etc/nginx/conf.d/default.conf && nginx -t'` passed.

### M0.1b · Durable history

- `.venv/bin/pytest -q tests/test_core/test_database.py tests/test_models/test_{job,run,tag,target,maintenance}_model.py --tb=short` passed 43. This includes orphan refusal, interrupted schema replacement, foreign keys on pooled connections and bounded write contention. `.venv/bin/mypy app/core/db.py app/models --follow-imports=silent` passed 10 files.
- `.venv/bin/python -m pytest -q tests/test_services/test_expiry.py --tb=short` passed 32. `.venv/bin/mypy app/services/expiry.py` passed. The journal commits before unlink. Reconciliation can finish metadata cleanup or cancel an untouched intent. A changed identity blocks both. Sidecars larger than 4 MiB are held for inspection.

- Archival replaced the temporary refusal in M0.1a. `.venv/bin/pytest -q tests/test_api/test_{jobs,targets,groups,tags}_api.py tests/test_services/test_{jobs,targets,groups,tags}_service.py --tb=short` passed 57. Archived IDs stay attached to existing history and cannot be scheduled. Names remain reserved.
- `npm test -- --run src/pages/tests/{Dashboard,Jobs,Targets}.test.tsx` passed 27 after updating archive confirmations and dashboard gaps. `npm test -- --run src/pages/tests/Dashboard.test.tsx` passed 22 after connecting observed timestamps and next actions.

### M0.1c, M0.2b and M0.3 · Local integration

- `.venv/bin/python -m pytest -q tests/test_services/test_safe_retention.py --maxfail=1 --tb=line` first failed on the missing storage boundary. The positive control now expires 28 surplus files from 30 verified generations, retaining 30 historical rows. A stale decision, active reader, month of failures, changed policy, missing sidecar or same-size corruption keeps the old bytes. `.venv/bin/python -m pytest -q tests/test_api/test_retention_flow.py --tb=short` passed with a changed repository marker and subsequent valid apply.
- `.venv/bin/pytest -q tests/test_core/test_scheduler_maintenance.py -k queued --tb=line` reproduced a disabled queued job reaching cleanup. `.venv/bin/python -m pytest -q tests/test_core/test_scheduler_maintenance.py tests/test_core/test_database.py --tb=line` passed 42 after adding an execution-time guard and removing obsolete SQL echo and table deletion utilities.
- `npx vitest run src/api/client.test.ts src/pages/tests/Options.test.tsx` passed 14. The single-use preview lasts five minutes and is discarded on process restart. From the repository root `sh frontend/test-ingress.sh` passed in an isolated Nginx container with a synthetic session verifier. Unauthenticated asset, UI and API requests failed. Authenticated API requests got the verified role despite forged headers. No real login flow was used.
- `.venv/bin/python -m pytest -q tests/test_services/test_{safe_retention,retention_service,expiry,storage_service,protection_service}.py tests/test_api/test_{retention_flow,settings_api,profile_privacy,health_api,protection_api,metrics_api,backups_api}.py tests/test_core/test_{scheduler_execution,scheduler_maintenance,lifespan,capture_process}.py --tb=line` passed 176 in 12.98 s. `.venv/bin/python -m pytest -q tests/test_backups_from_disk_service.py tests/test_documentation_contract.py --tb=line` passed nine. `.venv/bin/python -m pytest -q tests/test_core/test_capture_logging.py -k observer --tb=line` reproduced a marker in a traceback and passed after switching to fixed diagnostics.

- `.venv/bin/python -m pytest -q tests/test_core/test_scheduler_execution.py -k queued --tb=line` caught a queued backup still dispatching after disable, then passed. `.venv/bin/python -m pytest -q tests/test_services/test_safe_retention.py -k automatic_expiry --tb=line` passed both positive controls after fixing a detached test session. One eligible copy expired after capture and through nightly dispatch.
- `.venv/bin/python -m pytest -q tests/test_api/test_backups_api.py -k untrusted --tb=line` failed three cases because the disk list echoed raw sidecar fields. `.venv/bin/python -m pytest -q tests/test_api/test_backups_api.py tests/test_backups_from_disk_service.py --tb=line` passed 11 after deriving dates and slugs from verified paths and checking plugin names against the registry. `.venv/bin/python -m pytest -q tests/test_services/test_storage_service.py -k unicode --tb=line` exposed a non-ASCII marker exception, then passed with wrong-store refusal.
- `.venv/bin/python -m pytest -q tests/test_services/test_safe_retention.py -k 'most_recent or only_readable' --tb=line` exposed the wrong choice when the most recent restore was of an older capture. `.venv/bin/python -m pytest -q tests/test_services/test_safe_retention.py -k successful_retries --tb=line` showed that two success rows from one run could displace the prior generation. Compare proof times and hold ambiguous runs. `.venv/bin/python -m pytest -q tests/test_services/test_safe_retention.py --tb=line` passed all 29 in 2.36 s.

### M0 review repairs

Neon's Standards/Spec pass identified five high priority defects and three smaller issues. The follow-up review caught an additional mount change during inventory. All results below use isolated fixtures.

- Viewer tag reads used to write backfill rows. Skipped retries hid failed attempts. Schema lookup accepted unregistered names and four permissive object schemas. `.venv/bin/python -m pytest -q tests/test_api/test_profile_privacy.py tests/test_plugin_schema_privacy.py tests/test_services/test_protection_service.py -k 'viewer_reads or busy_retry or unclassified or schema_lookup' --tb=line` reproduced seven failures. `.venv/bin/python -m pytest -q tests/test_api/test_{profile_privacy,tags_api,plugins_api,metrics_api}.py tests/test_plugin_schema_privacy.py tests/test_services/test_{protection,tags}_service.py --tb=line` passed 77.
- Artifact and metadata publication stay pinned to the verified directory through a mount change. `.venv/bin/pytest -q tests/test_core/test_artifacts.py tests/test_sidecar.py tests/plugins/test_postgresql_plugin.py::test_backup_publishes_private_validated_archive_and_sidecar --tb=short` passed 35. `.venv/bin/pytest -q tests/plugins/test_{bazarr_plugin,hindsight_plugin,profilarr_plugin,radarr_sonarr_lidarr_plugins,readarr_prowlarr_plugins}.py -k 'backup or publication or publish' --tb=short --maxfail=4` passed 226. Moving Termix and Bazarr validation to private local scratch kept symlink refusal intact. `.venv/bin/python -m pytest -q tests/plugins/test_audiobookshelf_plugin.py::test_backup_rejects_missing_reference_and_bad_json tests/plugins/test_termix_plugin.py -k 'backup or false_success_after_publication' --tb=line` passed nine.
- The worker terminates child processes and descendants on shutdown, then verifies the capture root again before crediting a backup. `.venv/bin/python -m pytest -q tests/test_core/test_capture_process.py tests/test_core/test_subprocesses.py tests/test_core/test_scheduler_execution.py tests/test_core/test_lifespan.py tests/test_services/test_storage_service.py --tb=short` passed 58.
- Interrupted preview replay, pending deletion counts and maintenance summaries are visible. In frontend, `npm test -- --run src/pages/tests/{MaintenanceJobs,Options}.test.tsx` passed 12. From the root `sh frontend/test-ingress.sh` passed.
- `.venv/bin/python -m pytest -q tests/test_services/test_safe_retention.py -k 'full_data_reads or failed_expiry' --tb=line` reproduced two failures. `.venv/bin/python -m pytest -q tests/test_services/test_{safe_retention,expiry}.py tests/test_api/test_retention_flow.py --tb=line` passed 63. Nine copies with seven candidates took 16 full reads instead of 58. Each unlink still checks the candidate digest and all surviving file and metadata identities under the lock.
- Disk discovery runs in a timed child. Unreadable artifacts, metadata I/O errors, missed deadlines and repository changes return unavailable evidence. `.venv/bin/python -m pytest -q tests/test_backups_from_disk_service.py tests/test_api/test_backups_api.py --tb=line` passed 17, including the new previously failing same-marker swap. `.venv/bin/pytest -q tests/test_services/test_storage_service.py -k transient_swap --tb=line` initially failed. The observer now reads through its pinned descriptor as well as checking visible identity at completion. `.venv/bin/pytest -q tests/test_services/test_{storage_service,expiry}.py --tb=line` passed 17 storage tests and exposed an unprovisioned scratch fixture. After provisioning, `.venv/bin/pytest -q tests/test_services/test_{expiry,safe_retention}.py --tb=line -x` passed 62.
- Updated the optional self-recovery fixture to authenticate and use external profiles. Collected only, no claim of restored application boots.

### M0 exact-image verification

- `RUN_POSTGRESQL_DOCKER_DRILL=1 .venv/bin/python -m pytest -q tests/integration/test_postgresql_docker_drill.py --tb=short -x` first failed after 155.18 s. The drill expected the pre-0.4.4 PostgreSQL privilege rules. The now-authorized shared reader reached the scheduler, which refused an unreadable bind mount. The negative probes now use pg_monitor, pg_signal_backend and database CREATE, and real captures include membership in pg_read_all_data, CONNECT and TEMPORARY.
- `docker info --format '{{.SecurityOptions}}'` showed rootless mode. A temporary 0700 directory owned by the caller appeared as 0:0 in its namespace. From backend, `docker build -t hb-m0-probe:246364d .` and `docker run --rm --network none --user 0:0 --read-only --tmpfs /tmp:rw,noexec,nosuid,size=128m --cap-drop ALL --security-opt no-new-privileges:true -v "$d:/backups:rw" -e HB_REPOSITORY_ID=synthetic-drill hb-m0-probe:246364d python -c 'from app.services.storage import require_writable_repository; from app.core.plugins.loader import get_plugin; print(require_writable_repository(), get_plugin("postgresql").name)'` returned `/backups postgresql` with a synthetic marker. The image makes packaged application code readable across build umasks. Only the rootless fixture uses namespace uid 0. The host caller remains unprivileged and the runner drops all capabilities.
- Second invocation of the same drill passed both independent rounds in 138.98 s. Each captured two PostgreSQL 16 states, restored each into a fresh destination and compared content before and after restart. The negative cases included PostgreSQL 18, excess privileges, corruption, substituted staging, SQL failure and cancellation. The test removed its private resources.
- The independent reviewer found no remaining high-priority mount-swap issue after examining commit 246364d. The optional self-backup and other application image drills were not run.

### M0 repository checks

- `backend/.venv/bin/python backend/scripts/check_version.py` returned 0.4.4. No release, tag or publication.
- `(cd frontend && npm run lint && npm test -- --run && npm run build)` passed 76 tests across 12 files, lint and production build. Vite reported a 619 kB JavaScript chunk before gzip.
- `(cd backend && .venv/bin/pytest -q)` ran in 459.15 s with 1,710 passing, 17 opted out and six failures. The SFTPGo and Termix fixtures had conflated unexpected secret properties with relative paths. Three schema tests expected retired configuration fields. The editable install reported 0.4.1. Split schema and plugin errors, asserted secret omission, corrected the profile fixtures and ran `.venv/bin/python -m pip install --no-deps -e .`. `.venv/bin/pytest -q --lf --tb=line` passed all six. Aggregate 1,716 passing, 17 opt-in skips. The PostgreSQL image results above are separate.
- In backend, `.venv/bin/mypy app && .venv/bin/black --check app tests && .venv/bin/isort --check-only app tests` passed mypy on 108 source files and Black on 201 files. isort flagged six test files. Ran `.venv/bin/isort` on those files, then `.venv/bin/black --check` and `.venv/bin/isort --check-only` on the six, both clean. Rechecked the target schema test after its final edit. `git diff --check` passed.

**M0 checkpoint.** Local safety branch `release/m0-safety` ready for separate review. No external session provider, legacy installation, live mount, production credentials or alert routing tested. Preserve independent protection for disabled plugins. Next up is the controller-free fixture round trip on the v2 development branch.

## Historical billing pilot at 723accc

The original lab and commands below belong to that revision. Use [the new kit](../../docs/OFFLINE-KIT.md) for Plan 025.

### Disconnected kit

Used the pinned billing images in [the lab guide](billing.md). A first
daemon startup with the default port driver failed during namespace setup.
The documented isolated configuration with port driver disabled started
with zero images and containers. From backend, with a fresh private
directory `d` and the three pinned references in invoice, MySQL and nginx order,
the exercise used the following commands.

```sh
XDG_RUNTIME_DIR="$d/run" XDG_CONFIG_HOME="$d/config" DOCKERD_ROOTLESS_ROOTLESSKIT_NET=none DOCKERD_ROOTLESS_ROOTLESSKIT_PORT_DRIVER=none dockerd-rootless.sh --data-root "$d/data" --exec-root "$d/exec" --host "unix://$d/docker.sock" --pidfile "$d/pid" --bridge=none --iptables=false --ip6tables=false >"$d/daemon.log" 2>&1 &
export DOCKER_HOST=unix:///run/user/1000/docker.sock
docker build -t hb-reader-lab:simplify .
digest=$(.venv/bin/python scripts/offline_kit.py create "$d/kit" reader=hb-reader-lab:simplify invoice=$(head -1 /tmp/hb-pins) mysql=$(sed -n '2p' /tmp/hb-pins) nginx=$(tail -1 /tmp/hb-pins))
export DOCKER_HOST="unix://$d/docker.sock"
docker info --format '{{.Images}} images {{.Containers}} containers'
.venv/bin/python scripts/offline_kit.py verify "$d/kit" "$digest"
.venv/bin/python scripts/offline_kit.py import "$d/kit" "$digest" > "$d/images.json"
export HB_READER_IMAGE=$(.venv/bin/python -c 'import json,sys; print(json.load(open(sys.argv[1]))["reader"])' "$d/images.json")
RUN_BILLING_DRILL=1 HB_RESTIC_BINARY=/tmp/hb-tools/usr/bin/restic .venv/bin/pytest -q -s tests/integration/test_billing_drill.py -x --tb=short
```

The verified index was `46fc5834b6a10c2794b754a5d452c3b134a59a337bbed30875bbf1861261deca`.
The imported reader was `sha256:e3797909393ad7cac9586ca17b77ae4113892991991a95becfc40f1a243a61bb`.

All eight billing checks passed in 261.06 seconds. Both restored instances
retained invoice totals, decryption and exact document bytes across restart.
Both rejected a missing attachment. The second rejected a document from
the wrong generation. Times below start with the verified images loaded.

| Round | Writer pause | First file | Usable billing | Restart checked |
| --- | ---: | ---: | ---: | ---: |
| 1 | 3.28 s | 21.54 s | 45.27 s | 51.44 s |
| 2 | 3.55 s | 20.75 s | 43.52 s | 50.08 s |

- First capture `99690f8c-9250-4be5-a70e-9c20d711ce6e`,
  primary `e07ed3b2042ddb59f92a30711df310115d5301f3ded90a81e2966e8552db35a5`,
  external fixture `1ea0b727aac0ae7d41c4cff4c460e10394903d8dc85e6cf63fd48e9eaab17a89`,
  destination `117831b5-69a8-4b27-b4bf-fb6911365722`.
- Second capture `95a06774-45ff-4a0f-be8f-e90ea4ac7b9d`,
  primary `5f7ebed9dd1ea83d52965d62d519e5cc1d69a6cf4124ac2518aa477d032ab877`,
  external fixture `cade91e4185c6c93628e16fdfe2759f0cb88eab959e9834c190c5dc2ac2128ce`,
  destination `18ebc914-0cb3-4257-9bc4-64c4c700813d`.
