# Implementation Plans

Start with [Plan 026](026-workers-and-services.md) for the proposed local workers
and service-first console. [Plan 025](025-homelab-backup.md) and its
[coverage audit](025-audit.md) record the earlier pilot.
The isolated billing, [console](025-homelab-backup.md#milestone-3--operator-console),
[NAS and DMZ](025-homelab-backup.md#milestone-4--remote-capture-in-isolation)
and [work recovery](025-work.md) exercises passed. Keep the existing jobs
and Proxmox protection in place. No live handover was tested. The V2 rewrite is paused.

| Plan | Title | Priority | Effort | Depends on | Status |
| --- | --- | --- | --- | --- | --- |
| 001 | Establish the risk-ranked service backup plugin program | P0 | XL | — | IN PROGRESS |
| 002 | Add a consistent Gitea 1.27.1 backup and isolated restore plugin | P0 | L | 001 foundation | DONE (local) |
| 003 | Add consistent Homelab Backup self-backup and offline restore | P0 | M | 001 foundation | DONE (local) |
| 004 | Add a quiesced Standard Notes composite backup and isolated restore plugin | P0 | L | 001 foundation; downtime decision | BLOCKED |
| 005 | Add SFTPGo v2.7.5 control-plane backup and isolated restore | P0 | M | 001 foundation | DONE (local) |
| 006 | Add Paperless-ngx 2.20.15 native export and isolated restore | P0 | L | 001 foundation; execution-path approval | BLOCKED |
| 007 | Close every service inventory row in a coverage ledger | P0 | XL | 001 inventory | IN PROGRESS |
| 008 | Add Termix 2.3.2 encrypted-state backup and isolated restore | P0 | M | 001 foundation | DONE (local) |
| 009 | Add Audiobookshelf 2.36.0 control-plane backup and isolated restore | P1 | M | 001 foundation | DONE (local) |
| 010 | Add pfSense native encrypted configuration export and isolated restore proof | P1 | L | 001 foundation; restore-authority decision | BLOCKED |
| 011 | Add Hindsight 0.8.6 PostgreSQL backup and isolated restore | P1 | M | 001 foundation | DONE (local) |
| 012 | Add Bazarr 1.5.6 native backup and isolated restore | P1 | M | 001 foundation | DONE (local) |
| 013 | Add Profilarr 1.1.5 SQLite and Git backup with isolated restore | P1 | L | 001 foundation | DONE (local) |
| 014 | Add exact Readarr and Prowlarr native backup and isolated restore | P1 | M | 001 foundation; Servarr core | DONE (local) |
| 015 | Revalidate exact Vaultwarden 1.37.1 backup and isolated restore | P0 | L | 001 foundation; downtime decision | DONE (local) |
| 016 | Revalidate exact Invoice Ninja 5.13.31 native recovery | P0 | L | 001 foundation | DONE (local) |
| 017 | Revalidate PostgreSQL 16 logical archive recovery | P0 | L | 001 foundation | DONE (local) |
| 018 | Revalidate Cal.com 6.2.0 PostgreSQL recovery | P0 | L | 017 PostgreSQL | DONE (local) |
| 019 | Revalidate Oracle MySQL 8.4 schema recovery | P0 | XL | 001 foundation; privilege/consistency decision | BLOCKED |
| 020 | Revalidate Pi-hole 2026.07.2 Teleporter recovery | P1 | L | 001 foundation; consistency/source-authority decisions | BLOCKED |
| 021 | Revalidate Jellyfin 10.11.11 recovery | P2 | L | 001 foundation; boundary/downtime/authority decisions | BLOCKED |
| 022 | Revalidate Radarr, Sonarr, and Lidarr native recovery | P2 | L | 014 Servarr foundation | DONE (local) |
| 023 | Promote plugin-local services through production rollout | P0 | XL | completed local plugin milestones; approved production changes | TODO |
| [024](024-v2/README.md) | Build service-level recovery in Homelab Backup v2 | P0 | XL | 0.4.4 baseline and service inventory | PAUSED |
| [025](025-homelab-backup.md) | Audit coverage and prove backup and recovery across hosts | P0 | — | 0.4.4, M0 and V2 evidence | DONE (isolated) |
| [026](026-workers-and-services.md) | Run backups on each host and manage each service directly | P0 | — | 025 | PROPOSED |

Available statuses are `PROPOSED`, `TODO`, `IN PROGRESS`, `PAUSED`, `DONE`, `BLOCKED` and `REJECTED`.

## Dependency notes

- [Plan 024](024-v2/README.md) produced a safety branch and a recovery lab.
  [Plan 025](025-homelab-backup.md) compares those results with the original
  product and uses Plan 001 as a source of service-specific requirements.
- Plugin work covers consistent service export and restore. Artifact replication
  and 3-2-1 storage are separate infrastructure responsibilities.

## Considered and rejected

- No Proxmox VM-backup plugin: the user already has scheduled VM backups.
  Application-consistent exports may complement that layer, but must not
  duplicate VM-image backup.
- No bespoke plugins for stateless proxies, exporters, schedulers, runners, or
  caches; rebuild them from Git/images.
- No WordPress work: the service is no longer used and is outside this program.
- Do not assume the disabled whole-`/docker-apps` live-rsync job should return.
  Any replacement needs an explicitly approved, application-consistent design.
