# Connectivity · Test only an approved source

[Feature index](README.md) · [M0.2 access model](../foundation.md)

## How to reach it

Open **Targets**, choose **Add Target** or **Edit**, select an approved
profile, then use **Test connection**. The [form](../../../frontend/src/pages/Targets.tsx)
sends `{"profile_id":"example"}` to
[`POST /api/v1/plugins/{key}/test`](../../../backend/app/api/plugins.py).
The separate [saved-target probe](../../../backend/app/api/targets.py)
accepts `POST /api/v1/targets/{id}/test` without a body or query string.

Both paths require an authenticated operator, matching Origin and session
CSRF value. [Profile resolution](../../../backend/app/core/profiles.py)
reads `HB_PROFILES_FILE` and validates the source against its schema.
The [access contract](../../../docs/ACCESS.md) describes the infrastructure
file, excluded privileged plugins and session boundary. The
[plugin guide](../../../ADDING_PLUGINS.md) defines safe diagnostic messages.

## Driving it with local fixtures

```sh
(cd backend && .venv/bin/python -m pytest -q tests/test_access.py tests/test_api/test_profile_privacy.py tests/test_api/test_plugins_api.py tests/test_api/test_targets_api.py --tb=short)
(cd frontend && npm test -- --run src/pages/tests/Targets.test.tsx src/api/client.test.ts src/components/SessionBoundary.test.tsx)
```

The API fixture mounts a synthetic `test` source and creates disposable
operator headers. Use a controlled transport to verify the actual request
count and destination. Reject untrusted sessions, viewer writes, unbound
targets, plugin mismatches and caller overrides before plugin I/O.
Exercise a successful request, a failed probe and a profile removed after
saving. Search serialized responses, captured logs and rendered errors
for a synthetic marker. Test a 401 while a request is in flight and verify
the UI clears cached data without replaying a write.

## Gotchas

An error response can arrive after an outbound request. Verify the transport
spy along with the HTTP status. Connectivity establishes neither capture
success nor recovery. When M1.2 moves operations to a worker, verify the
assigned identity and removal of retired routes.
