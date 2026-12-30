# Homelab Backup backend

FastAPI serves the authenticated API. The same process owns APScheduler
and the target locks, so run one scheduler instance against a catalog.
The application image has no restore dispatcher.

## Development and testing

From `backend/`, use a virtual environment for installation and tests.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/pytest -q tests/test_access.py tests/test_api/test_profile_privacy.py
.venv/bin/pytest -q tests/test_core/test_database.py
```

The API `client` fixture uses an in-memory SQLite database, a stub scheduler,
a temporary source file supplied by `approved_profile` and the synthetic
operator identity from `proxy_headers`. Override these fixtures for negative
cases. Use a mock transport, disposable directories and synthetic markers.
No login service, production secrets or live deployment are needed.
The [test-only restore lab](tests/restore_lab.py) requires an in-memory
catalog and one preset disposable destination. See the
[drill contract](../docs/RECOVERY.md#recovery-drill).

## Runtime

Use the [Compose stack](../deploy/docker-compose.yml) with the
[access contract](../docs/ACCESS.md). Keep the backend port private.
The session verifier, browser origin, profile mount and two independent
channel and monitoring credentials are infrastructure inputs. The
scheduler uses Asia/Singapore time. Persistent paths are `/backups` and
`/app/db`. The application performs a transactional SQLite upgrade at
startup. See [database recovery](../docs/RECOVERY.md#sqlite-application-database)
before testing an upgrade against a disposable copy.

| Endpoint | Access |
| --- | --- |
| `GET /health`, `GET /ready` | Private process and readiness probes |
| `GET /metrics` | Private scraper with separate bearer token |
| `GET /api/docs`, `GET /api/openapi.json` | Authenticated application user |
| `GET /api/v1/protection/targets` | Authenticated protection summary |
| `GET /api/v1/plugins/profiles` | Authenticated profile IDs and plugin names |
| `POST /api/v1/plugins/{key}/test` | Operator, JSON body containing only `profile_id` |
| `POST /api/v1/targets/{id}/test` | Operator, empty body and no query parameters |

See [the plugin guide](../ADDING_PLUGINS.md) for save and probe payloads,
failure mapping and how to test a new plugin.
