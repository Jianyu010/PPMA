- 2026-11-02 — **Biweekly candidate freeze receipt distinguishes an acknowledged ref create (#1284)**:
  an annotated tag-object POST, same-candidate ref race or lost ref POST response can no longer
  claim `created: true`; exact-ref re-read still permits idempotent PASS without authorizing a
  release. An unacknowledged ref POST now reports `created_ambiguous: true` rather than
  claiming the run did not create the tag. Strict zero-network race/lost-reply tests cover
  both paths.
- 2026-11-02 — **OpenCode F2 must-fix / F3 suggestion follow-up (#2265)**:
  preserve acknowledged ref creation even when post-write verification BLOCKS;
  preserve unknown provenance on lost replies even when the final verdict is not PASS;
  classify a definitive HTTP 422 ref rejection separately from a lost reply.
  The redacted summary now records attempted/acknowledged/rejected ref POST counts.
  Added strict zero-socket tests for post-write read loss, lost-reply plus read
  loss, and 422 plus read loss; no policy, candidate SHA or release gate changed.
