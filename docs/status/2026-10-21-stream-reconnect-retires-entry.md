- 2026-10-21 — **A reconnected command stream retires its "disconnected" entry (#603)**: a
  confirmed outage still goes through ordinary memory intake (the entry is the model's), but the
  Core now records the entries a disconnect event created under `outages/<app>` and
  retires them deterministically, as the Core actor with the reconnect event as provenance, when
  an `ok` stream status for that app is ingested — in the same run as the disconnect, or at once
  when the ok was ingested first — never by deleting rows, and without trusting the model to do
  it. A repeat disconnect merges what the previous record still names into the new record.
