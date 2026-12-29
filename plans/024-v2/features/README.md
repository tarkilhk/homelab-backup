# Feature map · Runnable examples

[Plan 024](../README.md#developing-with-agents) · The commands in the
linked examples exercise M0 with synthetic fixtures.

| Operator question | Where to enter | What a passing test can miss |
| --- | --- | --- |
| [Can I recover billing without the console?](../../../docs/OFFLINE-KIT.md) | Plan 025, billing scheduler, encrypted snapshot and offline reader | A readable dump alone cannot prove a usable invoice and document |
| [Will cleanup erase my last readable backup?](retention.md) | Options, settings API, post-capture and maintenance | A no-op passes loss cases. Check a real, eligible deletion too |
| [Who may test a connection?](probes.md) | Target form and saved target | A denied response can arrive after an outbound request |

Link to an existing test when it explains the behavior. Add a page only
when a runnable path has unusual setup, multiple entry points or misleading
success signals. Keep credentials and deployment details out of examples.
