# Example Backend Playbooks (Illustrative Templates)

Replace these generic examples with your real services inside your **private** survival-kit repo. Each entry documents only what differs from the universal procedure in [`../SKILL.md`](../SKILL.md): external keys, isolation/UID quirks, non-trivial proof assertions, and boundary caveats.

---

## Pattern 1: MySQL/MariaDB + Storage + `APP_KEY` (e.g., `example_laravel_app`)
- **Compose source:** `<infra-repo>/docker.compose/example-laravel/compose.yaml`
- **External secret:** `APP_KEY` from your secret manager.
- **Isolation & quirks:** `--network none` on MySQL/MariaDB, `--network container:<db>` on app + nginx. Omit cron/queue workers and SMTP vars (`MAIL_MAILER=log`, `QUEUE_CONNECTION=sync`, `APP_URL=http://127.0.0.1`). Chown restored storage dirs to the app container's runtime UID:GID (e.g., `www-data` or `1500:1500`).
- **Proof:** Domain tables have rows (`>= 1`); Laravel bootstrap decrypts a stored encrypted column with `APP_KEY` (boolean check only); DB attachment/document rows match non-empty files on disk; after cold restart of DB + app + web, `GET /health` and `/login` return 200.
- **Caveat:** Flag any excluded upload volumes if attachment rows exist in DB.

## Pattern 2: PostgreSQL + Extension + Files (e.g., `example_postgres_app`)
- **Compose source:** `<infra-repo>/docker.compose/example-postgres/compose.yaml`
- **External secret:** App encryption secret (e.g., `SECRET_KEY_BASE` or `ENCRYPTION_KEY`) if used.
- **Isolation & quirks:** Match exact DB extension image (e.g., `pgvector`, `timescaledb-ha`, or `vectorchord` — run extension pre/post restore hooks such as `timescaledb_pre_restore()` / `timescaledb_post_restore()` when applicable). Omit background workers and external webhook/sync envs.
- **Proof:** Required extensions loaded; migration check exits `0`; crypto routine decrypts stored ciphertext with external key; DB file references match disk checksums; after cold restart, app login/API endpoint returns 200 with restored state (not first-run setup).

## Pattern 3: SQLite (+ Optional Multi-DB & Git/Files) (e.g., `example_sqlite_app`)
- **Compose source:** `<infra-repo>/docker.compose/example-sqlite/compose.yaml`
- **External secret:** None (or key file bundled inside `files/`).
- **Isolation & quirks:** `--network none`, exact app UID:GID, delete any stale `-wal`/`-shm`/`-journal` files before copying `database.sqlite` (or `databases/<label>.sqlite`) into place. Disable outbound mirrors, webhooks, and notifiers.
- **Proof:** `PRAGMA integrity_check;` returns `ok` and `PRAGMA foreign_key_check;` returns zero rows on every DB; if Git repos are included, `git fsck --full` exits `0`; after cold restart, app status/API endpoint confirms initialized state and restored item counts.

## Pattern 4: Native Backup API ZIP (e.g., `example_servarr` / `example_pihole`)
- **Compose source:** `<infra-repo>/docker.compose/example-native-zip/compose.yaml`
- **External secret:** None (API key lives inside `config.xml`/`config.yaml`, or use a throwaway password for native API upload).
- **Isolation & quirks:** `data/export` is a raw `.zip`. Verify `unzip -t`, check nested config/DB paths (some apps nest DBs under `/config/db/`), omit media/download mounts, and run `--network none`. For API-import apps (Pi-hole Teleporter, Jellyfin `/Backup/Restore`), boot a fresh container, import via API, and note any port change loaded from restored config.
- **Proof:** Extracted/restored DB passes `PRAGMA integrity_check;`; after cold restart, authenticated API endpoint (or local `dig @127.0.0.1` for DNS) returns restored records matching DB counts.
- **Caveat:** Document items omitted by vendor native archives (e.g., plugins, query logs, media libraries).

## Pattern 5: Encrypted SQLite Envelope (e.g., `example_encrypted_sqlite`)
- **Compose source:** `<infra-repo>/docker.compose/example-encrypted/compose.yaml`
- **External secret:** None if paired key file is inside the encrypted restic snapshot (`chmod 0600`, never log it).
- **Isolation & quirks:** Watch for apps whose `/health` endpoint does not query the database. Pre-boot, decrypt the envelope into a `0600` temp file, run `PRAGMA integrity_check;` + row count, and shred the temp file immediately.
- **Proof:** Envelope AEAD authentication and decrypted SQLite integrity pass; container logs show clean startup decryption; a DB-backed endpoint confirms initialized state both before and after a graceful cold restart.
