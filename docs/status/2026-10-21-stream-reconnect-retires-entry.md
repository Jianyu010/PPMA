- 2026-10-21 — **A reconnected command stream retires its "disconnected" entry (#603)**: a
  confirmed outage still goes through ordinary memory intake (the entry is the model's), but the
  Core now records the entries a disconnect event created under `streams/outages/<app>` and
  retires them deterministically, as the Core actor with the reconnect event as provenance, when
  an `ok` stream status for that app is ingested — never by deleting rows, and without trusting
  the model to do it.
