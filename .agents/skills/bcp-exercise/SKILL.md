---
name: bcp-exercise
description: Template for orchestrating a periodic multi-service BCP restore exercise from offsite cloud snapshots using operator-supplied restic keys.
disable-model-invocation: true
---

# Periodic BCP Restore Exercise (Public Template)

> **Customize privately:** Copy this skill into your own **private** survival-kit repository with your real service waves, offsite bucket coordinates, and host inventory.

Orchestrate a full-homelab disaster-recovery exercise from offsite cloud backups (e.g. Backblaze B2 / S3) using operator-supplied offline restic passwords, delegating each service drill to [`../restore-drill/SKILL.md`](../restore-drill/SKILL.md).

## Operating Rules

- **One upfront intake, then autonomous:** Collect offsite credentials and restic repository passwords once in Phase 1 via secure `0600` file delivery (`request_secret` with `delivery: "file"`) — never paste secrets into chat or logs.
- **Cold-disaster mode (no live infrastructure):** If your control server and Git/IaC server are unreachable, list snapshots directly from offsite storage (`restic --no-cache snapshots --json`), restore your Git server **first** using the version recorded in its embedded `RECOVERY.txt`, clone your infrastructure repo from the restored bare repo to recover all Compose declarations, and skip `import-receipt` until the catalog is rebuilt.
- **Continue-on-error:** A single failure never aborts the exercise. Tear down that drill to zero residue, record the failing phase and redacted error in the ledger, and continue.
- **Disposable scratch VM & resource hygiene:** Run multi-service BCP exercises on a dedicated disposable VM (>= 8 GiB RAM, >= 40 GiB free disk) — never on your live Docker host. Dispatch one scoped subagent per service, run heavy-RAM stacks serially, and prune unused drill images between waves.
- **Zero-residue & secret shred:** Delete `$BCP_SECRETS_DIR` and confirm zero `hb.drill=*` Docker artifacts remain even if the exercise stops early.

---

## Phase 1 — Operator Intake (Ask Once)

Create `BCP_ID="bcp-$(date -u +%Y-%m-%d)"` and `BCP_SECRETS_DIR=$(mktemp -d /tmp/hb-bcp-secrets-XXXXXX)` (`chmod 700`).

Ask the operator once for:
1. **Offsite storage access:** Bucket/prefix URL (e.g., `b2:<bucket>:<prefix>/<worker_id>`) and read-only cloud credentials delivered into `$BCP_SECRETS_DIR/cloud.env` (`0600`).
2. **Per-worker restic repository passwords** from offline custody, delivered into `$BCP_SECRETS_DIR/<worker_id>.password` (`0600`). Verify each password opens its repo via `restic --no-cache cat config` and matches the expected `repository_id`.
3. **External app-key source:** Confirm whether per-app encryption keys (`APP_KEY`, `SECRET_KEY_BASE`, etc.) come from your live secret manager or an offline/restored vault snapshot.
4. **Scratch VM confirmation:** Confirm the disposable drill host has Docker, pinned `restic 0.16.4`, and >= 40 GiB free (`df -h`).

**Gate 1:** All offsite repos authenticate and match `repository_id`, app-key source is confirmed, and disk headroom is verified.

---

## Phase 2 — Coverage & Drift Audit

1. Query `homelab_backup_control.db` (`GET /api/v1/services`) for all active services and their latest verified snapshots.
2. Compare against live Compose stacks to flag: unprotected stateful services, overdue/failing schedules, and catalog snapshots missing from offsite storage (replication lag).

**Gate 2:** Full service roster and all coverage/replication gaps are recorded.

---

## Phase 3 — Initialize Persistent BCP Ledger

Create `$BCP_ID-ledger.md` grouping every active service into recovery-priority waves so the exercise can resume across sessions:

```markdown
| Wave | profile_id | Worker | Status | Repo Source | Snapshot (12) | Receipt ID | Caveats / Notes |
| --- | --- | --- | --- | --- | --- | --- | --- |
```

- **Wave 0 — Recovery Foundations:** Backup control catalog, password vault(s), Git/IaC server, LAN DNS.
- **Wave 1 — Critical / Work Services:** Billing, finance, documents, notes, calendars, primary databases.
- **Wave 2 — Secondary / Media & Utilities:** Media managers, analytics, utilities.

**Gate 3:** Ledger file lists every active service as `pending`.

---

## Phase 4 — Execute Waves 0 → 1 → 2

For each `pending` service in wave order:
1. Run [`../restore-drill/SKILL.md`](../restore-drill/SKILL.md) Phases 1–7 against the offsite cloud repo using the operator-supplied password file.
2. Update `$BCP_ID-ledger.md` immediately (`passed`, `failed`, or `blocked`, plus `snapshot_id`, `receipt_id`, and any Layer 4 caveats).
3. Between waves (and before heavy-RAM services), confirm zero `hb.drill=*` leftovers and check `df -h` (pruning unused drill images if < 15 GiB free).

**Gate 4:** Every service in Waves 0–2 has a terminal status in the ledger.

---

## Phase 5 — Final Teardown & Secret Shred

Confirm zero `hb.drill=*` containers, volumes, or networks remain, remove `$BCP_SECRETS_DIR`, and verify `test ! -e "$BCP_SECRETS_DIR"`.

**Gate 5:** Zero drill artifacts and zero secret files remain on disk.

---

## Phase 6 — Executive BCP Report & Human-Only Sign-Off

Deliver a single secret-free report referencing `$BCP_ID-ledger.md`:
1. **Scorecard:** `passed / failed / blocked / total` per wave + offsite replication lag.
2. **Coverage & drift gaps** from Phase 2.
3. **Failures & remediation** for every non-passing service.
4. **Honesty caveats:** Consolidated list of partial-backup boundaries observed.
5. **Human-Only Sign-Off Checklist:**
   - [ ] Vault unseal shares verified intact in offline custody.
   - [ ] Master-password unlock spot-checked on restored password vault(s) and E2E-encrypted notes.
   - [ ] Excluded large media/files verified under separate offsite/RAID backup.
   - [ ] Offline emergency sheet confirmed up to date with the tested restic passwords.
