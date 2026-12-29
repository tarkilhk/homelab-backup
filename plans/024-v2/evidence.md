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
