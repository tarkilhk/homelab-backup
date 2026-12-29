# Feature map · Runnable examples

[Plan 024](../README.md#developing-with-agents) · The commands in the
linked examples exercise M0 and Plan 025 with synthetic fixtures.

| Operator question | Where to enter | What a passing test can miss |
| --- | --- | --- |
| [Can I recover billing without the console?](../../../docs/OFFLINE-KIT.md) | Plan 025, billing scheduler, encrypted snapshot and offline reader | A readable dump alone cannot prove a usable invoice and document |
| [Which copy passed a restore?](../../025-homelab-backup.md#milestone-3--operator-console) | Desktop and phone console exercises | A test of an older copy says nothing about a newer one |
| [What if the connection drops during a backup?](../../025-homelab-backup.md#reproduce-the-isolated-checks) | NAS and DMZ SSH interruption and recovery | Real writers may ignore the lab lock |
| [Can I use the recovered work data?](../../025-work.md) | Two detached restores for each of seven instances | The application exercises use synthetic data and test transport separately |
| [Will cleanup erase my last readable backup?](retention.md) | Options, settings API, post-capture and maintenance | A no-op passes loss cases. Check a real, eligible deletion too |
| [Who may test a connection?](probes.md) | Target form and saved target | A denied response can arrive after an outbound request |

Link to an existing test when it explains the behavior. Add a page only
when a runnable path has unusual setup, multiple entry points or misleading
success signals. Keep credentials and deployment details out of examples.
