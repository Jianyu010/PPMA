- 2026-11-02 — **Biweekly candidate freeze receipt distinguishes an acknowledged ref create (#1284)**:
  an annotated tag-object POST, same-candidate ref race or lost ref POST response can no longer
  claim `created: true`; exact-ref re-read still permits idempotent PASS without authorizing a
  release. An unacknowledged ref POST now reports `created_ambiguous: true` rather than
  claiming the run did not create the tag. Strict zero-network race/lost-reply tests cover
  both paths.
