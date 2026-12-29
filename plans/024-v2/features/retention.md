# Retention · Preserve the last readable copy

[Feature index](README.md) · [M0.1 delivery order](../foundation.md)

## Sub-features

Preview a saved policy, cancel it, request cleanup and understand a hold.
The same protection applies when a capture completes or maintenance runs.

## How to reach it

On 0.4.4 the Options page at `/options` exposes **Run Cleanup** after saving
a policy. It first requests a global preview. The settings API also accepts
a job and target pair. The post-capture path and scheduled maintenance enter
through the scheduler. Trace both pair and global paths when changing
[retention](../../../backend/app/services/retention.py). The old
`nightly_retention_cleanup` function also calls global cleanup. Exercise it in a local
fixture to verify it cannot bypass the shared veto.

## Driving it with local fixtures

From the repository root with dependencies installed, run the affected
command. These tests use local fixtures and mocked UI requests.

```sh
(cd backend && .venv/bin/python -m pytest -q tests/test_services/test_retention_service.py::TestRetentionService::test_preview_returns_dry_run_result tests/test_api/test_settings_api.py::TestRetentionPreview --tb=short)
(cd frontend && npm test -- --run src/pages/tests/Options.test.tsx)
```

At `eea3d13` four backend and two UI tests passed. The service example
expects one proposed deletion for its only old file. The UI fixture supplies
its own counts. Both describe the pre-fix behavior.

**First M0.1a change.** Seed an otherwise valid generation with matching
metadata and known bytes. Fix time, put its cut ten days ago and retain
seven days. Require zero candidates and a suspension reason. Confirm the
old behavior fails this test. Repeat with two newer damaged files.
M0.1a suspends all expiry. The test checks the surviving bytes. Production
digest checks begin in M0.1c before cleanup can resume.

| Entry | What to exercise in the isolated fixture | What proves it |
| --- | --- | --- |
| Preview | Request both pair and global scopes across overlapping jobs | Same protected IDs, no change to files or history |
| Manual | Cancel, then attempt apply against the veto | Cancel sends no apply request. The server independently prevents deletion |
| Post-capture | Finish a synthetic capture alongside unreadable evidence | A valid capture result and a separate hold, with old bytes intact |
| Scheduled | Drive the maintenance handler with the fixture database and store | Hold is visible after reopening history. No removal occurred |

## Gotchas

A permanent “keep everything” answer also passes the loss cases. M0.1c
needs a positive control with three verified generations and exactly one
removable copy. Vary a hold after preview and demonstrate rejection. Compare
actual files, sidecars, recorded history and eligibility before and after.
The current [scheduler test](../../../backend/tests/test_core/test_scheduler_maintenance.py)
stubs the retention function. That checks dispatch and reporting only.
