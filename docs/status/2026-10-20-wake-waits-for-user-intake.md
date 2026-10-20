- 2026-10-20 — **Requests posted together share one decide (#926)**: a Commander wake, before
  it takes the command lock, waits at most 30 s while a user's intake holds or waits for the
  space's ingest lock (`UrgentFirstLock.urgent_done`), so its decide sees that request too.
  Before, the second request waited for the whole first decide and then got a decide of its own
  (25.9 s on the command lock in the #688 profile's tail), or committed during it and made it
  ask again.
