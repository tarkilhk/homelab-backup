# Changelog

All notable changes to Homelab Backup are recorded here. This project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.5.5] - 2026-12-30

### Fixed

- Support Jellyfin 12.x `/Backup/Create` portable JSON table exports (`Database/*.json`) alongside Jellyfin 10.11/11.x `database/*.db` SQLite exports in `native_api.py` (validating `manifest.json`, `testzip()`, and JSON parsing of `Database/Users.json` / table dumps).
- Raise `_copy_stable_file` stabilization window to 30s (`60 × 0.5s`) and add brief HTTP download retries for Bazarr's asynchronous large ZIP writes.
- Fall back cleanly from local `backup_dir` reads to authenticated HTTP API downloads on `PermissionError` (e.g. `0600` Servarr/Bazarr manual backup zips).

## [0.5.4] - 2026-12-30

### Added

- **Native backup API & encrypted-DB worker adapters** (`app/control/native_api.py`):
  - `servarr` (Radarr, Sonarr, Lidarr, Prowlarr, Readarr): triggers official `POST {api_prefix}/command {"name":"Backup"}`, downloads/reads the resulting consistent `.zip` (reading `<ApiKey>` directly from `config.xml` or `api_key_file`), verifies `zipfile.testzip()` + `config.xml` + SQLite `PRAGMA integrity_check` on every `*.db`, and cleans up temporary manual backups.
  - `bazarr`: triggers `POST /api/system/backups` (reading `auth.apikey` from `config.yaml` or `api_key_file`), verifies `zipfile.testzip()` + `config.yaml` + `bazarr.db` `PRAGMA integrity_check`, and cleans up temporary manual backups.
  - `jellyfin`: triggers `POST /Backup/Create` (Jellyfin 10.11+ Backup API), verifies `manifest.json` + `database/*.db` `PRAGMA integrity_check` without requiring write access to `:ro` mounts.
  - `pihole`: authenticates via Pi-hole v6 `POST /api/auth`, streams `GET /api/teleporter`, always logs out via `DELETE /api/auth`, and verifies `etc/pihole/pihole.toml` + `gravity.db` `PRAGMA integrity_check`.
  - `termix`: stability-copies `.env` + `db.sqlite.encrypted` (+ optional `.opk/config.yml`), verifies Termix v2 AES-256-GCM envelope authentication + decrypted SQLite `PRAGMA integrity_check` in scratch (deleting decrypted temp file immediately), and archives the verified encrypted state.
- **SQLite auto-exclude & multi-DB support** (`app/control/cli.py`):
  - Uses `pysqlite3` (SQLite 3.51) when available so modern SQLite databases verify cleanly.
  - Automatically skips live SQLite DBs and their `-wal`/`-shm`/`-journal` siblings from accompanying `directories` archives so no torn DB copies are ever archived alongside `database.sqlite`.
  - Supports multi-DB `sqlite.databases` maps (`databases/<label>.sqlite`) alongside single-DB `sqlite.path`.
- **Tailored `RECOVERY.txt` manuals** for `servarr`, `bazarr`, `jellyfin`, `pihole`, `termix`, and multi-DB `sqlite`, verified by executable command tests in `tests/test_native_api.py`.
- Reclaim abandoned `.zipdb-*` and `.termix-*` scratch directories on worker startup.

## [0.5.3] - 2026-12-30

### Fixed

- Run worker heartbeat/sync on an independent daemon thread and drain manual backup/probe requests through a dedicated serialized queue thread, preventing APScheduler threadpool starvation and false `worker_offline` alerts during multi-service or >90s captures.
- Raise `restic backup` / `verify_member_stream` timeouts to `1800s` (keeping `60s` for quick metadata calls) and `mysqldump` / `pg_dump` timeouts to `900s` for large services (Gitea, Paperless, Hindsight, Immich DB).
- Log sanitized, password-redacted subprocess stderr on `mysqldump`, `pg_dump`, and `restic` failures so Loki immediately exposes root causes without leaking credentials.
- Classify pre-upload capture failures (`mysqldump`/`pg_dump`/`sqlite`/staging) as `capture_failed` instead of `publication_uncertain`; reserve `publication_uncertain` strictly for failures after `manifest_digest` is persisted immediately before `store.commit()`.

## [0.5.2] - 2026-12-30

### Fixed

- Pass `--column-statistics=0` to `mysqldump` 8.4.0 so MariaDB services (Monica, Firefly III) dump cleanly without `Unknown table 'COLUMN_STATISTICS'` errors.
- Handle WAL-mode SQLite databases on read-only (`:ro`) Docker bind mounts (Gitea, Vaultwarden) by falling back cleanly to a stability-checked copy in scratch before running `sqlite3.backup()` and `PRAGMA integrity_check;`.
- Raise worker CLI restic `timeout_seconds` to `600s` (and streaming staging deadline to `1800s`) so large services (Paperless-ngx, Gitea, Audiobookshelf, Immich DB) never time out at 60s, and reclaim abandoned `.stream-*`/`.mysql-*`/`.pg-*`/`.sqlite-*` scratch leftovers on worker startup.

## [0.5.1] - 2026-12-30

### Added

- **Self-documenting `RECOVERY.txt` restore manual inside every snapshot** (`app/control/recovery_manual.py`):
  - Automatically embeds a plain-English restore guide inside every backup listing exact archive contents, DB engine/name, host directory destinations, exclusions, extra keys needed, and copy-pasteable restore commands.
  - Verified on every backup readback (exact match, required sections, member documentation, and zero leaked secrets) plus executable end-to-end verification in `tests/test_recovery_manual.py`.
- **Human-readable snapshot tags** (`<profile_id>` alongside stable `service=<uuid>`), enabling `restic restore latest --tag <profile_id>` without needing the control server or UUID lookup while preserving native `restic forget --tag service=<uuid> --group-by tags`.
- **All 4 streaming worker capture primitives in `cli.py`** (`mysql`, `postgres` SQL/custom, `sqlite` online `backup()`, and `directories` with optional `host_path` & `excludes` globs), streaming directly through scratch disk (`write_backup_file` + `verify_member_stream`, up to 10 GiB without RAM buffering).
- **Generic validated service slugs** in `app/primary/exporter.py` so onboarding additional services requires only `homelab-infra` configuration with zero application releases.

## [0.5.0] - 2026-12-30

### Added

- **Autonomous per-host workers and central service-first control plane (Plan 026):**
  - Single backend image supporting `homelab-backup server`, `homelab-backup worker`, and
    `homelab-backup import-receipt` CLI modes.
  - Central SQLite catalog (`homelab_backup_control.db`, distinct from legacy catalogs)
    storing **Workers**, **Services**, and **Attempts** only, with zero source access,
    zero repository encryption keys, and zero retention/deletion privileges.
  - Outbound-only HTTPS worker synchronization (`POST /api/v1/worker/sync`) isolated
    from browser sessions (`404` on browser ingress) and metrics credentials.
  - Autonomous local worker scheduling (APScheduler + `worker_state.db`) that continues
    capturing and writing atomic Prometheus textfile heartbeats (`worker_heartbeat.prom`)
    even during central server outages.
  - Verified HTTPS append-only `restic 0.16.4` storage client (`--no-cache`, `--cacert`,
    credentials in scrubbed env only, stable `service=<uuid>` snapshot tags for native
    `homelab-infra` `restic forget`/`prune`).
  - External Prometheus worker alerting rules (`deploy/monitoring/workers.rules.yml`)
    validated with `promtool`.
  - Redesigned three-screen service-first web console (**Services**, **Activity**,
    **Settings**) with direct per-service schedules, probes, manual backups, archiving,
    and deduplicated redacted failure email notifications.
  - Isolated container-restart drills verifying all 8 work services (Invoice Ninja,
    Cal.com, Docker Gitea, NAS Gitea, Standard Notes, Paperless-ngx, Monica, Speakr)
    end-to-end through `LocalWorker`, verified HTTPS append-only storage, offline
    extraction, and `homelab-backup import-receipt`.

### Changed

- Retired legacy tag-dispatch Jobs/Groups/Tags/Targets/Runs/Maintenance screens and
  routes, SSH pull execution (`app/primary/pull.py`), and in-app retention cleanup
  scheduling (now owned by native `restic 0.16.4` on the NAS via `homelab-infra`).
  All 21 backup plugin modules remain preserved under `backend/app/plugins/`.

## [0.4.4] - 2026-12-15

### Fixed

- Allow PostgreSQL `pg_dump` view-definition `RULE <schema> <view> _RETURN <owner>`
  TOC entries for catalog-verified views while still rejecting user-defined
  rewrite rules or rules targeting non-views.
- Raise Servarr SQLite validation VM-step budget (`_MAX_SQLITE_VM_STEPS`) to
  `100_000_000` for larger healthy libraries (such as 300+ MiB Lidarr DBs) and
  stage private validation scratch directories under local `tempfile.gettempdir()`
  instead of the backup output mount (avoiding slow NFS random SQLite I/O).

## [0.4.3] - 2026-12-14

### Changed

- Allow a single shared read-only PostgreSQL backup role (including PostgreSQL's
  built-in `pg_read_all_data` role) across multiple databases on a shared
  cluster while retaining all superuser, DDL, persistent write, security-definer,
  and unsafe role-membership guards.

## [0.4.2] - 2026-12-14

### Fixed

- Accept compatible Oracle MySQL 8.4.x server/Shell patch releases and
  PostgreSQL 16.x `pg_dump` patch differences while recording observed MySQL
  versions in sidecars and preserving strict source/restore checks (#15).
- Accept consistent Audiobookshelf 2.x database versions while retaining strict
  schema, integrity, root-user, and metadata checks, recording observed
  `server_version` in archive details and sidecars, and binding isolated
  restore sentinels and validation to that exact version (#16).
- Accept Invoice Ninja 5.x releases when live API and `backup.json` versions
  match, record observed `application_version` in sidecars, and enforce exact
  version matching on isolated restores (#17).
- Bind native Lidarr 3.x, Sonarr 4.x, and Radarr 6.x/7.x backups and restore
  workers to per-operation observed application, LinuxServer package, and
  SQLite migration identity while preserving legacy exact fallbacks (#18).
- Update Invoice Ninja drill negative-version fixture to a non-5.x version so
  `_assert_exact_archive_negatives` matches the 5.x export validator.

## [0.4.1] - 2026-12-11

### Fixed

- Accept pinned official `vaultwarden/server` SemVer tags and digest references
  dynamically by verifying OCI version/revision labels, live `/api/version`,
  and official `RepoDigests`, spawning backup/restore helpers from the verified
  container's own local image ID, recording observed version/digest/revision/
  migration metadata in manifests and sidecars, and still enforcing exact
  version, digest, revision, and migration equality during isolated restores.

## [0.4.0] - 2026-08-22

### Changed

- Revalidate Vaultwarden 1.37.1 with coherent stop-based component backups,
  exact image/layout checks, strict private artifacts, isolated fresh-container
  restores, rollback, and two clean Web Vault note/attachment recovery rounds.
  File Sends are unused and remain outside the client-level recovery claim.

## [0.3.3] - 2026-08-21

### Fixed

- Treat absent Audiobookshelf `metadata/items` and `metadata/authors`
  directories as empty native state when the read-only metadata root itself is
  present, while retaining strict failure for a missing root or unsafe entries.

## [0.3.2] - 2026-08-21

### Fixed

- Accept Audiobookshelf 2.36.0 databases upgraded through Sequelize migrations
  only when their optional `SequelizeMeta` table has the exact native schema.

## [0.3.1] - 2026-08-21

### Fixed

- Make release tests derive plugin discovery versions from the installed
  package and preserve private permissions in the archive-tamper fixture.

## [0.3.0] - 2026-08-21

### Added

- A version-pinned Gitea 1.27.1 plugin with consistent native dumps, bounded
  Docker transfers, isolated labeled-destination restores, and verified rollback.
- A Homelab Backup self-backup plugin with consistent online SQLite snapshots,
  private versioned artifacts, and strict create-only offline restores verified
  by two isolated exact-image boots.
- A SFTPGo 2.7.5 control-plane plugin with credential-free online SQLite
  snapshots, transient-state scrubbing, and create-only restores verified by
  two fresh exact-image boots.
- A Termix 2.3.2 encrypted-state plugin with read-only stable snapshots,
  private strict artifacts, create-only local restores, and two authenticated
  exact-image recovery drills.
- An Audiobookshelf 2.36.0 control-plane plugin with read-only online SQLite
  snapshots, bounded native metadata capture, private strict artifacts, and two
  create-only exact-image recovery drills; audiobook and ebook media stay out
  of scope.
- A Hindsight 0.8.6 plugin with least-privileged PostgreSQL 18 logical dumps,
  exact full-TOC validation, and transactional create-only restores verified by
  two fresh exact-image boots and restarts. Backup attempts snapshot only their
  non-secret database identity, and restore execution is disabled outside an
  explicitly authorized isolated drill.
- A Bazarr 1.5.6/LinuxServer ls349 control-plane plugin using the native online
  SQLite backup, strict attribution and artifact validation, structural sidecar
  evidence, and RestoreService-staged create-only local restores verified by
  two exact-image boots and restarts. Media and subtitle payloads remain
  separate recovery prerequisites.
- A version-pinned Profilarr 1.1.5 plugin that combines a live SQLite snapshot
  with a stable, self-contained all-ref Git bundle, rejects unsettled repository
  state, publishes a private strict composite artifact, and reconstructs all
  authoritative application state through a create-only local restore. Radarr,
  Sonarr, Git hosting, credentials, and production restore remain outside its
  boundary.
- Exact Readarr 0.4.18.2805 and Prowlarr 2.4.0.5397 control-plane plugins that
  create native backups through the API, stream them from narrow read-only
  backup mounts, validate and publish them privately, clean up only the
  attributed native copy, and prove isolated upload/restart recovery in two
  clean exact-image drill rounds. Books, download data, and external services
  remain separate prerequisites.
- Exact Radarr 6.3.0.10514-ls313, Sonarr 4.0.19.2979-ls320, and Lidarr
  3.1.0.4875-ls38 control-plane adapters over the hardened Servarr module, with
  fixed read-only native-backup mounts, strict bounded archive validation,
  structural sidecars, exact post-publication cleanup, and twelve fresh local
  restores proving content through two restart cycles across two clean rounds.
  Media and download payloads remain separate recovery prerequisites.
- A hardened exact Invoice Ninja 5.13.31 native export/import contract with
  strict signed-download and archive validation, private transactional
  artifacts, fresh local-only RestoreService imports, application-level marker
  checks, and two clean exact-image drill rounds. Restore remains honestly
  partial because the vendor importer does not reliably recover embedded
  document bytes into a fresh private destination.
- A strict PostgreSQL 16 named-database recovery module with denied-write source
  probes, private bounded custom archives, exact catalog/TOC provenance,
  descriptor-bound transactional restores, and two clean PostgreSQL 16.14
  backup-to-fresh-restore drill rounds.
- A strict Cal.com 6.2.0 adapter over the PostgreSQL 16 recovery module with
  exact migration/catalog/control-plane profiles, stable online A/B archives,
  fresh transactional RestoreService destinations, and exact-image boot/restart
  proof in two clean rounds. Restore remains `partial` because application
  configuration, encryption keys, external providers, and lifecycle are external.

### Changed

- Sidecars now bind every newly written artifact to its byte size and SHA-256
  digest. Artifacts created by older versions without both fields are rejected
  by validation and restore; create fresh backups before upgrading.
- Generic Oracle MySQL recovery is explicitly classified as a legacy-only,
  blocked contract after exact MySQL Shell 8.4.0 testing returned zero while
  warning that consistency could not be guaranteed with the proposed
  schema-scoped identity. Broader privileges or a proven quiescence boundary
  require an explicit decision before implementation resumes.
- Pi-hole Teleporter recovery is explicitly classified as legacy-only and
  decision-gated after exact 2026.07.2 source review proved sequential,
  non-atomic export and no endpoint-scoped read-only credential. A consistency
  policy and source-authority policy require explicit approval before current-
  contract implementation resumes.
- Jellyfin recovery is explicitly classified as legacy-only and decision-gated
  after exact 10.11.11 source review proved the native database/file archive is
  not one coherent snapshot, omits plugin/device and other `/config` state,
  requires unrestricted Administrator authority, and has no terminal or
  rollback-aware restore result. Boundary/downtime, omitted-state inventory,
  credential-authority, and restore-claim decisions are required before
  current-contract implementation resumes.

## [0.2.1] - 2026-08-15

### Fixed

- Remove Jellyfin's server-side staging archive after the validated central
  artifact and sidecar are committed, preventing unbounded staging growth.

## [0.2.0] - 2026-08-15

### Added

- A canonical SemVer release version, synchronized package metadata, and
  immutable versioned container tags.
- Backup protection status, Prometheus metrics, and truthful run outcomes for
  missing, overdue, skipped, partial, and failed backups.
- Recovery sidecars and isolated restore workflows for the supported plugins.
- Repeatable compatibility drills for all eleven homelab backup plugins.

### Changed

- Hardened plugin backup validation, process timeouts, overlap handling, and
  memory usage against the component versions deployed in the homelab.
- Made the backend image run as an unprivileged user by default.

### Fixed

- Reconciled interrupted jobs and eliminated successful runs with no matching
  target-run records.
- Repaired Pi-hole v6 authentication and current database, Servarr, Jellyfin,
  Invoice Ninja, Vaultwarden, and WordPress backup behavior.

[Unreleased]: https://github.com/tarkilhk/homelab-backup/compare/v0.5.5...HEAD
[0.5.5]: https://github.com/tarkilhk/homelab-backup/compare/v0.5.4...v0.5.5
[0.5.4]: https://github.com/tarkilhk/homelab-backup/compare/v0.5.3...v0.5.4
[0.5.3]: https://github.com/tarkilhk/homelab-backup/compare/v0.5.2...v0.5.3
[0.5.2]: https://github.com/tarkilhk/homelab-backup/compare/v0.5.1...v0.5.2
[0.5.1]: https://github.com/tarkilhk/homelab-backup/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/tarkilhk/homelab-backup/compare/v0.4.4...v0.5.0
[0.4.4]: https://github.com/tarkilhk/homelab-backup/compare/v0.4.0...v0.4.4
[0.4.0]: https://github.com/tarkilhk/homelab-backup/compare/v0.3.3...v0.4.0
[0.3.3]: https://github.com/tarkilhk/homelab-backup/compare/v0.3.2...v0.3.3
[0.3.2]: https://github.com/tarkilhk/homelab-backup/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/tarkilhk/homelab-backup/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/tarkilhk/homelab-backup/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/tarkilhk/homelab-backup/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/tarkilhk/homelab-backup/releases/tag/v0.2.0
