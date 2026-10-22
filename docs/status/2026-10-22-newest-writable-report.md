- 2026-10-22 — **The newest `writable` report wins (#1123)**: once EventKit reports a calendar
  item `writable: true` again, the Commander reads it as changeable at its next wake, even while
  the background lane has not taken the report in yet, so it moves the original
  (`eventkit.move_block`) instead of adding a copy. The Core keeps the newest changeability
  report per app item in `SYSTEM_SPACE` (`changeability/<space>/<app>/<item id>`, the id
  case-folded) the moment the event is recorded; the Commander's view and intake both apply it,
  so an older report reached later never wins, in either direction.
