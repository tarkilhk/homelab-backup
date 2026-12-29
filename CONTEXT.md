# Homelab Backup v2

Vocabulary for the proposed service recovery model in [Plan 024](plans/024-v2/README.md).

## Language

**Recovery scope** is what the operator wants back, such as one attachment,
a billing instance or the services needed to resume work.

**Service instance** is one independently recoverable deployment. A second
installation of the same application has its own identity and evidence.

**Source** is the authoritative dataset or writer shared by one or more
service instances. Two names for the same source still share its write risk.

**Occurrence** is one scheduled or requested operation. An **attempt** is
one try at fulfilling it. Several attempts can belong to one occurrence.

**Cut** is the instant represented by a consistent set of source data.
The cut can precede publication by minutes.

**Capture** is the result of taking one cut of a source. Retrying an upload
can create another copy of that capture. Reading the source again at a new
cut creates a distinct capture.

**Copy** is a stored instance of a capture. Two copies can share a failure
domain, such as a storage administrator or a site.

**Recovery point** is a consistent set of captured components for a scope.
A point can be usable for a single file and incomplete for a whole service.

**Eligible point** is a recovery point at or before the incident whose
required data and prerequisites are available under the specified loss
scenario at evaluation time.

**Drill** is a recovery exercise in isolation. Its result concerns the
specific copy, scope, recipe and runtime exercised.

**Hold** is a reason a copy must be preserved. A held copy can still be
unreadable. Preservation and eligibility answer different questions.
