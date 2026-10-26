- 2026-10-26 — **The nightly watchdog writes once and keeps one alarm per night (#1312)**:
  `GitHub.call` retried every method, so a POST whose response was lost (a timeout, a 5xx, a
  proxy that dropped the reply) was sent again: a second dispatch ran a second night, a second
  `POST /issues` opened a second alarm, a second comment repeated the marker. A write is now
  sent once — `call` retries only GETs, and `once()` reports an ambiguous write as `(False,
  None)` — and each caller re-reads the state instead of repeating itself: a dispatch that timed
  out is not dispatched again, an issue whose response was lost is looked up by title, a comment
  is found by its `<!-- nightly-missing:<date> -->` marker, and a write that left nothing
  behind raises instead of reporting success. The hourly host timer and the `nightly-watch.yml`
  fallback share no lock, so both can open an alarm for one night within seconds: `check` now
  closes the same-titled duplicates, keeping the lowest number (the one people and the nightly's
  own close path already know) with a "Duplicate of #N" comment. A close is confirmed by
  re-reading the open alarms and says so when an issue is still open.
