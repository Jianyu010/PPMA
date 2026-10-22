- 2026-10-22 — **A failed trim no longer raises the trim trigger (#1148, part of #677)**: Only a
  trimming pass whose every ask answered records the size it left in `surface/size` and so moves
  the next trigger. A pass with a failed ask keeps the last complete pass's result and records
  `retry_at`, and no trim runs until an hour later (`TRIM_RETRY`). Before this, each timed-out
  pass raised the trigger, from 64k to 337k on the owner's install in one day; a record from
  before this has no `complete` mark, so the trigger falls back to the base once. Trim slices are
  16k (`TRIM_SLICE_TOKENS`, was 32k) and a trim ask has up to 240 s, because live Codex slice
  answers ran 13–22k output tokens and the ones still writing at 120 s timed out; the whole pass
  is bounded at 240 s (`TRIM_PASS_SECONDS`), since it holds the space's ingest lock. The trim framing now
  names rule 10, so the model stops proposing retirements of app records that get dropped.
  Jurisdiction is stricter about leaving `until` out: every situation gets one, and no episode
  moves to `profile` only to stay. `until` is still the only way an entry leaves (owner): there
  is no age-out.
