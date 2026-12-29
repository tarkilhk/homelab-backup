---
name: verify-homelab-backup
description: Exercise the scheduled billing pilot against disposable SQLite, restic and offline application fixtures.
---

Read AGENTS.md and plans/025-homelab-backup.md. Use backend/.venv.
From backend run `.venv/bin/pytest -q tests/test_primary.py` for dispatch,
history and interruption. For limits use `tests/test_billing_limits.py`.
Opt into `tests/integration/test_primary_restic.py` with HB_RESTIC_BINARY
set to a pinned local binary. For the external rule simulation run
`tests/test_pilot_monitoring.py` with promtool on PATH. Check skips.

For the exact exercise follow docs/OFFLINE-KIT.md. Use a new disconnected
rootless daemon and disposable fixtures only. Never use live volumes, real
keys, an existing catalog or a production restore. Check both known totals,
attachment bytes, matching logos after restart, wrong keys and rejection of
missing and mixed documents. Verify cleanup and record evidence in Plan 025.
Never print raw logs, environment variables, credentials or response bodies.
