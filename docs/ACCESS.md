# Application access and approved sources

Use one HTTPS origin for the UI and API. The
[Compose stack](../deploy/docker-compose.yml) publishes only the frontend on
`127.0.0.1:8081`. A trusted TLS ingress on that host accepts the configured
hostname and handles login. The backend has no published port. Keep the
Compose network private to the app and required monitoring clients. A secure
session verifier, login flow and TLS ingress must be supplied separately.

## Request path

1. Set `HB_PUBLIC_ORIGIN` to the exact browser origin such as
   `https://backup.example.test` without a trailing slash. Reject other
   hostnames at ingress. Keep cross-origin resource sharing disabled.
2. Set `HB_SESSION_URL` to a trusted private HTTPS verification endpoint
   reachable from the frontend container. Its certificate must validate
   against the container's CA bundle. Keep this URL under infrastructure
   control. The verifier receives the browser's Cookie header.
3. [Nginx](../frontend/nginx.conf) uses `auth_request` on the SPA, assets,
   API and API documentation. The internal `/_session` subrequest forwards
   cookies without the request body, bearer credentials or identity headers.
   Check session expiry, logout and revocation on every request. Return
   401 for missing or expired sessions, 403 for denied access, or 2xx with
   all five response headers below for a valid session. Return errors
   directly on API requests so the SPA can handle expiry.
4. Nginx overwrites the five proxy-only headers on `/api/` with values
   from the verifier. It removes Cookie and Authorization, preserves
   `Origin` and the browser's `X-HB-CSRF`, and forwards to
   `BACKEND_ORIGIN=http://backend:8080` on the private bridge. Protect that
   channel against interception. Reject ambiguous headers at ingress.
   Never log request headers, cookies, tokens, bodies or session details.

| Proxy-only header | Value supplied by the verifier |
| --- | --- |
| `X-HB-Proxy-Token` | Private channel token matching the backend file |
| `X-HB-User` | Stable nonempty printable ASCII account ID without commas |
| `X-HB-Role` | Exactly `viewer` or `operator` |
| `X-HB-Expires` | Future session expiration in integer Unix seconds |
| `X-HB-Session-CSRF` | CSRF value bound to this authenticated session |

Keep the verifier private. Anyone who obtains the channel token can forge an
operator identity. At login, deliver a separate HttpOnly session cookie and
an unpredictable per-session CSRF token in a JavaScript-readable
`__Host-hb-csrf` cookie with Secure, SameSite=Strict, Path=/ and no Domain.
Rotate both on login. The verifier must derive its CSRF response from trusted
session state. Nginx's internal check does not establish a login or issue
browser cookies.

For every method except GET and HEAD the client sends the current CSRF value
as `X-HB-CSRF`. The API compares it with the trusted session value and
requires the exact Origin. Reads may omit Origin. A foreign Origin, a CSRF
mismatch or insufficient permissions returns 403. Missing, expired or
unverified identity returns 401. The UI clears private query data, cancels
outstanding requests and asks for a new login after 401. Check Runs before
retrying an operation that might already have started. Never replay a write
automatically. Responses use `Cache-Control: no-store`.

Viewers may read data and POST `/api/v1/settings/retention/preview` with the
same Origin and CSRF checks. Other writes, including connection tests,
require an operator. Neither role can initiate a restore. The API exposes
only the verified actor and role to route handlers through `request.state`.

## Deployment inputs

Use [the sample environment](../deploy/.env.sample) for file **paths** and
non-secret settings. Provide the following files outside Git. They must be
readable by the backend container's non-root user.

| Compose host path | Backend setting | Purpose |
| --- | --- | --- |
| `HB_PROXY_TOKEN_PATH` | `HB_PROXY_TOKEN_FILE` | Channel token shared with the verifier |
| `HB_METRICS_TOKEN_PATH` | `HB_METRICS_TOKEN_FILE` | Separate private monitoring token |
| `HB_PROFILES_PATH` | `HB_PROFILES_FILE` | Infrastructure-approved source profiles |

Generate the two tokens independently with high entropy. Use one printable
ASCII value per file without commas or spaces. A trailing newline is allowed.
Missing, unreadable or empty token files deny access. The backend reads the
mounted files per request. After rotation, verify the container sees the
new files, especially when replacing a bind-mounted file by rename.

The frontend's `/health` checks Nginx only. Private backend `/health` and
`/ready` accept anonymous reads. A private scraper must use
`Authorization: Bearer <token>` against backend `/metrics`. Keep monitoring
off the browser ingress. A session grants no metrics access.

## Source profiles

The JSON file maps a stable profile ID to exactly `plugin_name` and
`config`. This example uses the controller's own SQLite source.

```json
{
  "catalog": {
    "plugin_name": "homelab_backup",
    "config": {"database_path": "/app/db/homelab_backup.db"}
  }
}
```

Choose non-sensitive IDs of 1–80 ASCII letters, digits, dots, underscores
or hyphens, starting with a letter or digit. Profiles can contain service
credentials. Keep them read-only, out of browser state and logs, and
separately recoverable. Use dedicated least-privilege source accounts.
Where the plugin defines a mode, supply `source`. Provision only the
necessary read-only source mounts and network routes. The sample stack
mounts the backup store and application database only.

The UI lists profile IDs and plugin names. The API validates the chosen
configuration against the plugin schema when saving or probing a binding.
Only a profile reference is stored on new targets. Missing or invalid
bindings appear as **Unbound**. This includes old targets with embedded
configuration. An operator must explicitly rebind each one. Recheck the
source identity and schedule before relying on it. Rebinding does not erase
previous database copies or logs. Protect them and rotate exposed credentials.

## Host privileges unavailable in the web scheduler

[Profile resolution](../backend/app/core/profiles.py) excludes restore
destinations and the plugins below. Their presence in the plugin registry
or previous drill evidence does not mean they can currently capture data.

| Plugin | Operations requiring separation |
| --- | --- |
| Gitea | Docker socket inspection, exec, stop/start, helper containers and archive transfer |
| Vaultwarden | Docker socket reads of image and container metadata and files, exec, stop/start and a snapshot helper with access to sensitive vault data |
| WordPress | Executes a configurable WP-CLI binary against a mounted site and accesses its files and database |

Keep the Docker socket and host execution credentials out of the web
deployment. These sources require a separately restricted executor before
capture can resume. Other plugins can require dedicated database clients,
read-only file access or narrowly scoped HTTP credentials. A successful
profile check establishes connectivity only.

## Local verification

From `backend/` run the synthetic middleware and application tests.

```sh
.venv/bin/python -m pytest -q tests/test_access.py tests/test_api/test_profile_privacy.py
```

The tests use a disposable catalog and temporary credentials. Deployment
verification still needs evidence for the actual TLS boundary, session
revocation, header replacement, token rotation and backend isolation.
