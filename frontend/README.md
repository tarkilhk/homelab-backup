# Homelab Backup console

The React application sends same-origin requests through the
[API client](src/api/client.ts). Production Nginx uses
[`auth_request`](nginx.conf) to verify each UI and API request. It requires
`HB_SESSION_URL` and `BACKEND_ORIGIN` at startup. See the
[access contract](../docs/ACCESS.md) for the TLS ingress, login service,
cookies, proxy-only headers and private API network.

## Local tests

From `frontend/` install the locked dependencies with Node 22 and run the
focused Vitest suites against synthetic responses.

```sh
npm ci
npm test -- --run src/api/client.test.ts src/components/SessionBoundary.test.tsx src/pages/tests/Targets.test.tsx
```

Use `npm run lint` and `npm run build` for the frontend gates. The Vite
development server does not provide the production authentication boundary.
Never put a channel token, service credentials or profile file in a Vite
variable, browser storage or frontend test fixture.

## Operator behavior

- Targets lists approved source profiles by ID and plugin name. **Test
  connection** probes the selected profile. A target with no valid binding
  displays **Unbound** and requires an approved profile before capture.
- The client reads the current `__Host-hb-csrf` cookie for each unsafe
  request. A 403 leaves the session intact. A 401 cancels requests and
  clears the query cache. Check Runs after login before repeating a write.
- Runs displays history. Recovery drills run only in the backend test lab.
- Destructive confirmation starts on Cancel. Enter activates the focused
  control.

## Theming

Tailwind utilities use CSS tokens from [theme.css](src/styles/theme.css)
via [index.css](src/index.css). The accent selector saves the chosen color
locally. Use [the theme helper](src/lib/theme.ts) for programmatic changes.
