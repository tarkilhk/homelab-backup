# Billing execution sheet · isolated Linux amd64 pilot

Historical two-location exercise at `723accc`. Plan 025 reuses the image pins
and business assertions with [one disposable primary](../../docs/OFFLINE-KIT.md).

The three literal tags in the assessed Compose revision resolve to these
Linux manifests. The lab Docker image store reports those same digests as local image IDs. Check the actual application, database and client versions
in the disposable lab. Do not re-resolve a moving tag during recovery.

| Role | Declared tag | Linux amd64 digest |
|---|---|---|
| Invoice Ninja | 5.14.1 | da464a12c1f486afe70ed2fdb68e6aebc0a13073c11c882a0ec64d1cb5f3e70e |
| MySQL server and mysqldump | 8.4.13.1 | 5f6879400661ce93f2d9080c9855cb8b3e2a65b1a509986abb21e78f44268b00 |
| nginx | 1.31.11 | 144b24fd704def7924df78fac0fc838b95c576bdf332d36884b285eca2a010ad |

The [upstream image project](https://github.com/invoiceninja/dockerfiles)
and inspected entrypoint use Laravel. This experiment qualifies only local
storage/app, public/logo and the ninja schema. The immutable public build
comes from the kit. Logs, caches, sessions, external integrations, alternate
public roots, custom code and remote stores are outside scope. Check key
generation separately. Do not infer upstream support for a particular
deployment from successful startup. The [MySQL dump manual](https://dev.mysql.com/doc/refman/8.4/en/mysqldump.html)
covers required privileges and the concurrent DDL limitation. Use the
matching 8.4.13 client, no MySQL Shell or native import.

Use the reviewed recipe ID invoiceninja_composite, revision 1 and fixed
database, private, public, inventory schema. The assigned disposable
worker owns an isolated process namespace, no external interface, scheduler
or queue consumer. Stop ingress and PHP, verify termination, fence database
writers and DDL, take a complete dump and final file pass. Resume and
confirm health before sealing. Refuse unconfirmed states, incomplete objects,
unsupported storage or identity mismatch. No caller-supplied commands.
A failed resume requires inspection before another attempt. A non-disruptive
alternative would need a positively observed database snapshot and matching
immutable file snapshot under the same barrier. No such volume capability or
production interruption allowance is assumed. Live scheduling stays blocked.

Capture two paired revisions with different totals and documents. Destroy the
source and primary access, recover each independently under a new name.
Check original bytes separately, decrypt the expected value through Laravel
and read client, invoice, currency, total and document through the application
before and after restart. Refuse missing files and mixed revisions. Keep a
failed or incomplete pair distinct from two application proofs. Never point
the harness at an existing deployment.
