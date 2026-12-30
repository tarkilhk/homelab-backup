# Retention · Preserve the last readable copy

[Feature map](README.md) · [M0.1](../foundation.md)

## Reach the decision

Open Options and preview the saved policy. Compare the proposed IDs, sizes,
holds, storage availability and policy revision. Cancel leaves files alone.
An operator can confirm the current decision once. A changed hold, policy,
reader, inode or digest invalidates it. Previewing requires an authenticated
session. Never use live files to test cleanup.

The [settings API](../../../backend/app/api/settings.py), post-capture hook
and scheduled maintenance call the same [planner](../../../backend/app/services/retention.py).
Manual confirmation posts the returned preview ID as JSON. Pair requests
include both job and target IDs and still account for other covering jobs.
The [expiry journal](../../../backend/app/services/expiry.py) commits before
unlink. After an interruption the next pass may complete metadata cleanup
or clear an intact intent. It never repeats the original data removal.

## Exercise with synthetic fixtures

```sh
(cd backend && .venv/bin/python -m pytest -q tests/test_services/test_{safe_retention,retention_service,expiry}.py tests/test_api/test_settings_api.py tests/test_core/test_scheduler_{maintenance,execution}.py --tb=short)
(cd frontend && npm test -- --run src/pages/tests/Options.test.tsx)
```

## Gotchas

A no-op passes the data-loss tests. In the positive control with 30 healthy
generations, confirm the eligible files and sidecars disappear while all
history remains. Re-run with a failed month, damaged newer file or a hold
added after preview. A mocked dispatch test only checks routing. Check
on-disk bytes and expiry timestamps in the service tests as well.
