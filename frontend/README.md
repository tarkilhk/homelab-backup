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

For the browser exercise, prepare the backend's test environment in
`backend/.venv` and run these commands from `frontend/`.

```sh
npm run install:browser
npm run test:browser
```

Playwright starts a loopback-only Vite server and a disposable FastAPI
fixture on ports 15173 and 18765. It uses a private SQLite catalog, synthetic
source and memory store. The fixture supplies the proxy identity. The client
reads its synthetic CSRF cookie. Screenshots for both widths are under
`node_modules/.tmp/playwright/`. The exercise previews suspended cleanup
and leaves deletion disabled. It does not test the deployed ingress.

## Operator behavior

- The dashboard puts work first. Use the `Work` tag on a target or its group
  for shared plugins. Invoice Ninja, Gitea, Cal.com, Hindsight and SFTPGo
  receive work priority automatically. The list covers configured targets
  only. An absent service needs its own entry before it can appear.
- **Verified backup** ages from the source cut for the encrypted pilot,
  and from export completion for files. The pilot records worker readback
  at publication. Present availability remains unknown. For files, a fresh
  repository observation must identify the exact copy. **Untested** includes
  services without a recorded test of the newest verified backup.
- Jobs shows which scheduler interprets cron. The lab worker uses UTC and
  the web scheduler uses Asia/Singapore. Monday is 0. Disabling a schedule
  still permits **Run now**. Follow the run number to see its current status.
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
