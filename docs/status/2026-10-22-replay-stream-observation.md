- 2026-10-22 — **Stream observations land in a fixed order (#1047)**: the liveness observer
  walks its streams sorted, so the first `ppma.app_stream_status` events of streams observed
  together no longer take an order — and ULIDs — that follow the observer's insertion history.
  The record/replay night pins that one observation before the history import, so both takes
  ask the same gate questions and carry the same entries in the same places.
