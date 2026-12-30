## AGENTS.md — Operating Guide for Coding Agents

This repository is agent-ready. Use this document as your entry point for rules, conventions, and task workflows.

### Key docs you will need
- Adding plugins (canonical, step-by-step): `ADDING_PLUGINS.md`
- Contributing workflow: `CONTRIBUTING.md`
- Backend readme: `backend/README.md`
- Frontend readme: `frontend/README.md`
- Approved profiles and authenticated request path in `docs/ACCESS.md`
- SQLite upgrades and isolated drills in `docs/RECOVERY.md`
- Live snapshot restore drills: `.agents/skills/restore-drill/SKILL.md`

If you are asked to add a new backup plugin, follow `ADDING_PLUGINS.md` exactly. It defines the authoritative interfaces, discovery contract, schema expectations, and required tests.

### Working style and expectations
- Prefer small, focused edits with clear diff scopes.
- Write tests first for new behavior; mock external IO and networks.
- Keep changes simple and deterministic; avoid unnecessary abstractions.
- Do not log secrets; redact tokens/passwords in all logs and messages.
- For backup artifacts, use `create_backup_artifact()` or `write_backup_bytes()`
  from `app.core.plugins.artifacts`. These helpers publish a non-empty artifact
  atomically under `/backups/<target_slug>/<YYYY-MM-DD>/` and write its sidecar.
  Return `{ "artifact_path": "..." }` only after the helper completes.
- Every new backup capability must include a restore workflow and declare an
  accurate `restore_capability`. Use `backend/tests/restore_lab.py` with an
  in-memory catalog and a disposable fixture-bound destination. Keep restore
  dispatch outside the application package. Production restores are forbidden.

- The [isolated billing pilot](docs/OFFLINE-KIT.md) uses the release's
  private staging version of `write_backup_bytes` in `app.primary.artifacts`.
  Only a verified encrypted snapshot earns success. Keep Docker access
  and application restore in disposable tests. Use the [local verification
  skill](.agents/skills/verify-homelab-backup/SKILL.md).

### Mandatory design rule — no overengineering

Choose the simplest design that meets the recovery and operator requirements.
Before adding a service, worker, protocol or abstraction, identify the concrete
workload, the failure it prevents and why existing tools cannot handle it.
Before removing a capability, account for the affected services, operator
workflows and recovery evidence. A smaller codebase alone is insufficient.
See [Plan 025](plans/025-homelab-backup.md) for the proposed direction.

### Verification economy

Use an escalating verification ladder for each milestone:

1. While editing, run only the smallest test or static check that exercises the
   changed public seam.
2. Once the behavior is stable, run the affected focused suite once.
3. Run one Standards/Spec review cycle and address its actionable findings in
   one repair pass. Repeat review only for a new P0/P1 finding.
4. Run the expensive exact-image drill once after code and focused checks are
   stable. If it fails twice, stop the drill loop and diagnose with a targeted
   reproducer.
5. Run repository-wide backend/frontend gates once, after the focused suite,
   review, and exact drill are green.

Reuse fresh evidence when no relevant code, fixture, dependency, or contract
has changed. Record exact commands and results in the milestone plan. Keep one
milestone active at a time and pause before starting the next milestone. Use a
scoped subagent only when its bounded task can replace root-agent work; do not
duplicate implementation or verification across agents.

### Backend specifics (high level)
- **Virtual environment required**: When running backend commands (e.g. `pip`, `pytest`), always use a venv to avoid externally-managed-environment errors. Create with `python3 -m venv .venv` in `backend/`, then use `.venv/bin/pip` and `.venv/bin/pytest`, or activate first. Full steps: `backend/README.md` (Development and testing).
- Plugin contract and discovery are defined under `backend/app/core/plugins/` and `backend/app/plugins/`.
- Tests live in `backend/tests/` and use `pytest`/`pytest-asyncio`. Prefer `httpx.MockTransport` for HTTP-based plugins.

- Database upgrades use the versioned transaction in `backend/app/core/db.py`.
  Test upgrades on disposable databases and preserve all historical ownership.
- Use the `approved_profile` and `proxy_headers` pytest fixtures for local
  source and session inputs. Keep authentication enabled in route tests.

### Plugin connectivity failures

`test()` returns `True` only after complete success and raises a specific
exception on failure. `backend/app/core/profiles.py` resolves the approved
source and maps failures to safe public messages. See `ADDING_PLUGINS.md`
for the exception mapping and probe test examples. No web task may require
an unrestricted Docker socket or arbitrary host commands.

### Frontend specifics (high level)
- Targets selects an approved `profile_id`. Keep credentials and arbitrary
  configuration out of frontend payloads, logs, responses and fixtures.
- Plugin schemas validate server-owned configuration. Mark secret fields
  `writeOnly` and omit credential defaults and examples.

### Typical tasks and where to look
- Add a new backup plugin: See `ADDING_PLUGINS.md` (includes scaffolding, schema, tests, and artifact conventions).
- For schema and probe changes, exercise the [profile tests](plans/024-v2/features/probes.md) and preserve the safe response contract.
- Extend backend APIs: Follow patterns in `backend/app/api/` and ensure tests cover new routes.
- Maintenance jobs: Scheduled maintenance tasks (e.g., retention cleanup) are tracked separately from backup jobs. See `backend/app/models/maintenance.py`, `backend/app/services/maintenance.py`, and `backend/app/api/maintenance.py`. Maintenance jobs use deterministic `key` identifiers (never hardcode numeric IDs).

### PR readiness checklist
- Frontend lint/build and backend mypy/Black/isort checks pass.
- New or changed behavior is covered by tests; all tests pass locally.
- No secrets in code, logs, or docs.
- For plugins: discovery works, schema is returned by the API, `test` is non-destructive, `backup` writes an artifact to the correct path and returns it, and sidecar metadata is written for disaster recovery.

### Notes for automation
- When invoking tools or commands programmatically, prefer absolute paths for reliability.

Keep this file up to date when workflows or conventions change so agents can operate autonomously and safely.
