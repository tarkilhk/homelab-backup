# Connectivity · Test only an approved source

[Feature index](README.md) · [M0.2 access model](../foundation.md)

## Sub-features

An authorized operator checks an approved service. A reader can learn why
a probe failed without receiving configuration values.

## How to reach it

In 0.4.4, **Test** in the Targets form sends unsaved configuration through
the [plugin route](../../../backend/app/api/plugins.py). The
[saved-target route](../../../backend/app/api/targets.py) uses persisted
settings. Treat them separately during M0. The v2 worker accepts only the
approved service ID and revision.

## Driving it with local fixtures

```sh
(cd backend && .venv/bin/python -m pytest -q tests/test_api/test_plugins_api.py::test_invoice_ninja_public_discovery_schema_and_connectivity tests/test_api/test_targets_api.py::test_targets_test_endpoint --tb=short)
```

Both tests passed at `eea3d13`. They exercise the current routes using
stand-ins. The existing saved-target test accepts malformed configuration
on update and observes the later probe failure. Change that expectation
with M0 validation.

For M0.2 use a synthetic secret marker, a controlled transport and two
roles. Deny the viewer and the operator's unapproved override before I/O.
Check both paths. With an approved operator, return a safe success and then
a controlled failure. Verify the destination and request count independently
and search serialized results, captured logs and visible errors for the
marker. Repeat with an expired session. In M1.2, verify the worker acts
under its assigned identity and the retired routes are absent.

## Gotchas

An error response can arrive after a request has already left the app.
A disabled button cannot establish server enforcement. Keep transport
observations and operator-visible results together. A successful connection
does not establish that a backup can be restored.
