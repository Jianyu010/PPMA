- 2026-10-22 — **A PPMA block can be rescheduled, and only a PPMA block (#1001)**: the Google
  Calendar connector gains `gcal.move_block` (`UPDATE`, reversible), the first half of the
  education domain's study-block output (#182, M5). The handler reads the event first and refuses
  with `Refused` — an explainable no-write outcome — unless this install's `ppma_instance` tag
  says PPMA created it, so a personal meeting is never trampled. A `PATCH` names only the new
  instants, keeping the block's title and the tags that link its echoes; a lost response or a
  crash after the write is reconciled by reading the block back and comparing its instants, so a
  retried command moves it once. The block's own echo stays suppressed as before, and a later
  user edit still becomes `gcal.event_changed`. The offline `FakeCalendar` accepts `PATCH` and can
  drop its response or crash after applying it. Tests cover the move, the refusal, the lost
  response, crash recovery, the unchanged earlier behaviour, and the declared effect.
