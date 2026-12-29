# Feature map · Runnable examples

[Plan 024](../README.md#developing-with-agents) · The commands in the
linked examples exercise 0.4.4 with synthetic fixtures. Each page separates
the observed baseline from the planned fix.

| Operator question | Where to enter | What a passing test can miss |
| --- | --- | --- |
| [Will cleanup erase my last readable backup?](retention.md) | Options, settings API, post-capture and maintenance | A passing preview test expects the only old file to be eligible for deletion |
| [Who may test a connection?](probes.md) | Target form and saved target | A denied response can arrive after an outbound request |

Link to an existing test when it explains the behavior. Add a page only
when a runnable path has unusual setup, multiple entry points or misleading
success signals. Keep credentials and deployment details out of examples.
