# Plan 024 execution evidence

## M0 · Safety repairs in progress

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
