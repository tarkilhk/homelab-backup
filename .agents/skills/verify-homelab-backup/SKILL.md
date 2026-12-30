---
name: verify-homelab-backup
description: Exercise scheduled billing recovery, restricted NAS and DMZ pulls and work-service restores with disposable fixtures.
---

Read AGENTS.md and plans/025-homelab-backup.md. Use backend/.venv.
From backend run `.venv/bin/pytest -q tests/test_primary.py` for dispatch,
history and interruption. For limits use `tests/test_billing_limits.py`.
Opt into `tests/integration/test_primary_restic.py` with HB_RESTIC_BINARY
set to a pinned local binary. For the external rule simulation run
`tests/test_pilot_monitoring.py` with promtool on PATH. Check skips.

For remote pull changes use `tests/test_remote_pull.py` and
`tests/test_remote_barrier.py`. Follow Plan 025 milestone 4 for the opt-in
loopback SSH and PostgreSQL fixtures. Check that a dead writer leaves an
alarm, an interrupted transfer earns no success and a lost publication
reply yields one verified point with the source disconnected. Verify the
four restored data sets after removing the source and catalog. These tests
do not establish real application pause or recovery behavior.

For work-service changes follow plans/025-work.md. Use its pinned images
and client on a separate disconnected rootless daemon. Verify two fresh
captures and detached restores per affected source. Check the application
assertions and wrong-source and wrong-destination failures. Record limits
separately for each instance. These fixtures do not test live routes.

For the exact exercise follow docs/OFFLINE-KIT.md. Use a new disconnected
rootless daemon and disposable fixtures only. Never use live volumes, real
keys, an existing catalog or a production restore. Check both known totals,
attachment bytes, matching logos after restart, wrong keys and rejection of
missing and mixed documents. Verify cleanup and record evidence in Plan 025.
Never print raw logs, environment variables, credentials or response bodies.
