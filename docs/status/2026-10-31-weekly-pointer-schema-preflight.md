# 2026-10-31 — Read-only Weekly pointer GraphQL schema probe (#1284)

Added an optional main-only workflow and offline parser tests for the first safe
production-CAS preflight. The workflow uses a read-only GitHub Actions token to
fetch only trusted main code and query GraphQL schema introspection and repository identity, then uploads a
redacted artifact. It performs **no GraphQL mutation or ref/tag write**.

A `SCHEMA_OBSERVED` receipt proves only that the `updateRefs` name and
required input fields are visible to the runner. It **does not prove** token
write permission, server-atomic behavior, or a successful `latest-weekly-pass`
update; all those remain BLOCKED until separately authenticated physical proof.
A malformed, inaccessible or partial schema is BLOCKED, never PASS. The
existing Weekly, candidate, release, merge-gate and Gate Queue workflows are
unchanged. This is not the final #1284 acceptance or a release authorization.
