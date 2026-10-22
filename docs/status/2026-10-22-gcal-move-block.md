- 2026-10-22 — **A PPMA block can be rescheduled, and only a PPMA block (#1001)**: the Google
  Calendar connector gains `gcal.move_block` (`UPDATE`, reversible), the first half of the
  education domain's study-block output (#182, M5). The handler reads the event first and refuses
  with `Refused` — an explainable no-write outcome — unless this install's `ppma_instance` tag
  says PPMA created it, so a personal meeting is never trampled. A conditional `PATCH`
  (`If-Match` with the etag just read) names only the new instants, keeping the block's title and
  the tags that link its echoes, and a block the user changed meanwhile is an explainable no-write
  conflict (412 → `Refused`) rather than an overwrite; a lost response or a crash after the write
  is reconciled by reading the block back, checking ownership again and comparing its instants, so
  a retried command moves it once. Each PPMA-written revision keeps its own receipt, so an
  incremental sync that replays an older one is still the block's own echo rather than a user
  edit, and the move holds the sync lock across its read, write and receipt so no sync can see
  the new revision before it is recorded. A block with no etag has no conditional write and is
  refused rather than patched unconditionally, and a block deleted before the write can be
  verified — or before it was even read — is an explained no-write refusal instead of the
  provider's bare 404. Recovery
  serializes the same way, and neither a read-back after a lost response nor crash recovery
  records a revision as the move's write when the block also changed beyond its instants since
  the write was prepared (the record the move read is kept as its baseline) or since sensing
  last saw it (title, status, recurrence) — a time zone changed without changing the instant
  counts too — so such an edit still becomes `gcal.event_changed`. The baseline outlives its
  handler until the SDK has committed that move's outcome, which is what makes it unnecessary,
  so a crash in that window cannot fall back to the weaker sensed fact; a sweep at startup and at
  the start of each move drops the decided ones, so a long-lived process does not accumulate
  them. A 410 from a recovery read — the move's or the add's — is the same explained failed
  outcome as a 404.
  A later user edit still becomes `gcal.event_changed`.
  The offline `FakeCalendar` accepts `PATCH` (honouring `If-Match`) over both its transport and
  loopback modes and can drop its response or crash after applying it. Tests cover the move, the
  refusal, a concurrent user edit, a sync racing a move, a replayed pre-move revision, lost
  responses, crash recovery, the unchanged earlier behaviour, and the declared effect.
