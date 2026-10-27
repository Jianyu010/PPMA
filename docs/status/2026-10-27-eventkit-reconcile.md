- 2026-10-27 — **EventKit's moves, deletes and completions reconcile with EventKit (#630)**:
  `eventkit.move_block`, `remove_block`, `complete_reminder` and `remove_reminder` are
  `runtime.tool()` handlers that call EventKit off the event loop, each with a `reconcile()` hook
  that reads the item back. A write interrupted after it landed (a crash, or a handler that raised)
  is reported `executed` and adopted, so the next poll does not report it; one that never landed
  is `failed`, "not repeated". Writes and their adoption hold the poll lock. `add_block` and
  `add_reminder` stay `local_tool`: EventKit has no invisible marker to reconcile a create (#1727).
