# Application access

Homelab Backup expects one authenticated HTTPS origin for the SPA and API.
Only the trusted authentication proxy may reach the backend application
port. Keep that port private, restrict it to the proxy and the necessary
probe and monitoring clients, and protect credentials in transit. Direct
browser access to a published backend port is unsupported.

## Proxy contract

Authenticate the SPA, assets, API and API documentation before forwarding
requests. Validate the current login on each request, including expiry,
logout and revocation. Reject untrusted hostnames. Map the identity to
one exact role. Remove every client-supplied copy of each proxy-only
header below, then set a single value based on the validated session.
Reject ambiguous or duplicate inputs. Never append a value to an incoming
identity header. Keep proxy credentials and session data out of logs.

| Proxy-only header | Value |
| --- | --- |
| `X-HB-Proxy-Token` | Private token shared by the proxy and backend |
| `X-HB-User` | Stable nonempty printable ASCII account identifier without commas |
| `X-HB-Role` | `viewer` or `operator` |
| `X-HB-Expires` | Session expiration as integer Unix seconds |
| `X-HB-Session-CSRF` | CSRF secret from the authenticated server-side session |

Preserve the browser's original `Origin` and `X-HB-CSRF`. Never fill in a
missing browser header or derive a trusted session value from it. Do not
forward login cookies or external identity-provider bearer credentials to
the application. A client that can supply the proxy token can impersonate
an operator. Limit access to its file accordingly.

## Session and CSRF handling

At authentication, create an independent, unpredictable CSRF token per
session. Use a secure server-side random generator and a cookie-safe ASCII
encoding such as base64url. Rotate the token with the session. Keep the
login credential in a separate HttpOnly cookie.

Give the SPA the CSRF value in `__Host-hb-csrf` with `Secure`,
`SameSite=Strict`, `Path=/` and no Domain attribute. This cookie must be
readable by the SPA. For each request other than GET or HEAD, the SPA
copies the current token to `X-HB-CSRF`. The backend compares that header
against the proxy-supplied session value. Cookie contents alone grant no
access. Do not place tokens in URLs or local storage.

Set `HB_PUBLIC_ORIGIN` to the exact browser origin, for example
`https://backup.example.test`, with no trailing slash. Keep cross-origin
resource sharing disabled. A foreign Origin is rejected on application
reads as well. An absent Origin is permitted only for reads.

## Backend and monitoring

Install `AccessMiddleware` from `app.core.access` on the entire FastAPI app.
Mount two independently generated high-entropy tokens as read-only files.
Use one printable ASCII token per file without spaces or commas. A trailing
newline is allowed. Supply each file path through its own setting.

- `HB_PROXY_TOKEN_FILE` authenticates the proxy.
- `HB_METRICS_TOKEN_FILE` authenticates the private scraper using
  `Authorization: Bearer <token>` on `/metrics`.

Missing, unreadable or empty token files deny access to their respective
surface. Updated file contents take effect on the next request. Keep
`/metrics` off public ingress. Only `/health` and `/ready` allow anonymous
reads. These endpoints must expose minimal process and readiness results.

Viewers can read application data and POST a retention preview at
`/api/v1/settings/retention/preview`. The preview still requires both
Origin and CSRF protection. Other writes require an operator. Neither
role grants production restore authority. Handlers receive
`request.state.actor` and `request.state.role`. The middleware removes
credentials and sets `Cache-Control: no-store`.

Invalid or expired authentication returns 401. Clear cached private data
and require a fresh login. A forbidden operation or failed request-origin
or CSRF check returns 403. Never automatically replay a write after a new
login. A session expiring during an already admitted operation prevents
new requests and does not establish whether the earlier operation finished.

## Local verification

From `backend/`, run `.venv/bin/python -m pytest -q tests/test_access.py`.
These tests use a disposable application and synthetic credentials.
They do not establish that a deployed proxy strips client headers,
isolates the backend port or enforces session revocation.
