---
name: restore-drill
description: Template for running an air-gapped container restore drill on a verified Homelab Backup snapshot, proving app boot and cold restart, tearing down cleanly, and importing the RestoreReceipt to update "Last restore tested".
---

# Isolated Restore Drill (Public Template)

> **Customize privately:** Copy this skill into your own **private** infrastructure or survival-kit repository before filling in real hostnames, internal IPs, repository URLs, or personal service inventories.

Prove a verified Plan 026 snapshot recovers in an **air-gapped**, disposable container stack, tear down to **zero residue**, and import a `RestoreReceipt` into `homelab_backup_control.db`.

## Invariants

- **Read-only toward production:** Touch only disposable containers, volumes, networks, and temp dirs. Tag every Docker object with `--label hb.drill=<DRILL_ID>`.
- **Air-gapped runtime:** Single-container apps use `--network none`. Multi-container stacks attach app/web/cache to the DB's `--network none` namespace (`--network container:<db>`) or a `--internal` bridge. Publish no host ports; probe `127.0.0.1` via `docker exec`.
- **App-only stack:** Start only the core DB/cache/app needed to read restored state. Omit cron, scheduler, queue-worker, CI-runner, and external sync sidecars, and omit live media/download/inbox mounts.
- **Secret & PII hygiene:** Pass external keys via `0600` files (`--env-file` or stdin) and throwaway passwords for drill DBs. Report counts, digests, HTTP codes, and boolean decrypt checks only — never print secrets or raw user rows.
- **Environment as source of truth:** Look up current container images and env-var names in your infrastructure Compose files, and inspect the snapshot's embedded `RECOVERY.txt` for exact archive layout.

## Example Backend Templates

See [`backends/example-backends.md`](backends/example-backends.md) for illustrative restore & validation patterns across each capture kind (`mysql`, `postgres`, `sqlite`, native ZIP, and encrypted SQLite). Replace it with your own service-specific playbooks in your private repo.

## Procedure

Run Phases 1–7 in order. Do not advance past a phase until its gate passes.

### 1. Resolve target snapshot

Query your control catalog (`/app/db/homelab_backup_control.db`, or `GET /api/v1/services/<service_id>`) for the target `profile_id`'s latest verified backup:

```sql
SELECT s.service_id, s.source_id, s.worker_id, a.repository_id,
       a.snapshot_id, a.manifest_digest, a.source_version, a.cut_time
FROM services s JOIN attempts a ON a.service_id = s.service_id
WHERE s.profile_id = '<profile_id>' AND a.kind = 'backup' AND a.status = 'verified'
ORDER BY a.finished_at DESC, a.rowid DESC LIMIT 1;
```

Create `DRILL_ID=$(uuidgen)` and `DRILL_DIR=$(mktemp -d /tmp/hb-drill-XXXXXX)` (`chmod 700`).

**Gate:** You hold exact `service_id`, `source_id`, `worker_id`, `repository_id`, `snapshot_id`, `manifest_digest`, and the service's restore playbook.

### 2. Pull & verify snapshot

Use pinned `restic 0.16.4` (`--no-cache`) against your offsite or local repository. Restore the **exact** `snapshot_id` (never `latest`) into `$DRILL_DIR/snap`:

```bash
restic --no-cache -r "$REPO_URL" -p "$PW_FILE" cat config \
  | python3 -c 'import json,sys; assert json.load(sys.stdin)["id"] == sys.argv[1]' "$REPOSITORY_ID"
restic --no-cache -r "$REPO_URL" -p "$PW_FILE" restore "$SNAPSHOT_ID" --target "$DRILL_DIR/snap"
```

Verify the `remote-v1` envelope (`sha256(manifest.json) == manifest_digest`, `manifest.source.source_id == source_id`, `data/export.meta.json` matches `manifest.json`, `sha256(data/export) == manifest.sha256`, `size == manifest.size_bytes`, non-empty `RECOVERY.txt`). Read `RECOVERY.txt` to confirm archive members.

**Gate:** Repository ID, `manifest_digest`, sidecar, `data/export` digest/size, and `RECOVERY.txt` all match.

### 3. Stage air-gapped stack & restore payload

Unpack `data/export` per `RECOVERY.txt`:

- **Tar payloads (`mysql`, `postgres`, `sqlite`, `directories`, `termix`):** `tar -xzf data/export -C "$DRILL_DIR/unpacked"`.
  - MySQL/MariaDB: import `database.sql` with `--binary-mode --local-infile=0`.
  - PostgreSQL: import `database.sql` with `psql -v ON_ERROR_STOP=1` (or `pg_restore --single-transaction --no-owner --no-acl` for `.dump`), enabling required extensions/hooks first.
  - SQLite (`database.sqlite` or `databases/*.sqlite`): remove stale `-wal`/`-shm`/`-journal` files before placing DBs; run `PRAGMA integrity_check;` (`ok`) before booting the app.
- **Native ZIP payloads (`servarr`, `bazarr`, `jellyfin`, `pihole`):** `data/export` is a raw `.zip`; validate with `unzip -t` and restore per the app's layout or native import API.

Place any required external app keys into `$DRILL_DIR/secrets.env` (`0600`). Boot the disposable stack with air-gapped networking and exact declared images.

**Gate:** Restore exited `0` with zero SQL/extraction errors and the stack is up and ready.

### 4. Prove recovery (pre-restart + cold restart)

Every service must pass all four layers:

1. **Storage/DB integrity:** SQLite `integrity_check` (+ `foreign_key_check`), SQL schema/migration + non-zero domain table counts, or `git fsck --full` / `nginx -t`.
2. **Crypto & cross-store parity:** Prove external keys decrypt real stored ciphertext (never printing plaintext) and DB file/attachment records match actual non-empty files (and checksums where stored) on disk.
3. **Cold restart (`restart_ok`):** Stop **every** container in the drill stack (app, web, cache, DB), start DB/cache then app/web, and re-run app-level HTTP/API/CLI readback **after** restart. Generic `/health` or TCP checks alone do not qualify.
4. **Boundary honesty:** Note any excluded external dependencies (media libraries, object stores, plugins) in the final report.

**Gate:** Pre-restart and post-restart assertions passed; both `readback_ok` and `restart_ok` are true.

### 5. Teardown & zero-residue check

Run unconditionally (including on failure):

```bash
docker ps -aq --filter "label=hb.drill=${DRILL_ID}" | xargs -r docker rm -f
docker volume ls -q --filter "label=hb.drill=${DRILL_ID}" | xargs -r docker volume rm -f
docker network ls -q --filter "label=hb.drill=${DRILL_ID}" | xargs -r docker network rm
rm -rf "$DRILL_DIR"
```

**Gate:** Zero containers, volumes, or networks match `label=hb.drill=${DRILL_ID}` and `$DRILL_DIR` is removed.

### 6. Import `RestoreReceipt` (only if Gates 1–5 all passed)

Write a strict `RestoreReceipt` JSON matching `backend/app/control/schemas.py` (`receipt_id` UUIDv4, `service_id`, `source_id`, 64-hex `repository_id`/`snapshot_id`/`manifest_digest`, UTC ISO-8601 `tested_at` with `Z`, `readback_ok: true`, `restart_ok: true`) and import it via the control server container:

```bash
docker exec -i <control-server-container> sh -ec '
  umask 077; cat > /tmp/hb-receipt.json
  trap "rm -f /tmp/hb-receipt.json" EXIT
  homelab-backup import-receipt --db /app/db/homelab_backup_control.db --receipt /tmp/hb-receipt.json
' < receipt.json
```

Confirm via `GET http://127.0.0.1:8080/api/v1/services/<service_id>` inside the control server that `service.last_restore_tested_attempt.snapshot_id == snapshot_id`.

**Gate:** `import-receipt` exited `0`, `/tmp/hb-receipt.json` is deleted, and the API reports the tested `snapshot_id`.

### 7. Report

Return a concise, secret-free summary: service & `snapshot_id`/`cut_time`, images tested, DB/file/crypto/post-restart proof results, boundary caveats, zero-residue confirmation, and imported `receipt_id`.
