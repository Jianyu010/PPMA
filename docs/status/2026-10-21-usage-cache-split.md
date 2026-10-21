- 2026-10-21 — **The usage panel splits cached and uncached tokens (#677)**: each row of the
  GUI's usage dock reads `<uncached> new · <cached> cached · <output> out · <calls> calls` in
  compact numbers (`/_local/status`'s `input_tokens` includes the cached part; the uncached
  part is `input_tokens - cache_read_tokens`, clamped at zero), with a line saying why cached
  input is cheap and
  a note line for asks whose engine did not report cache use. The warning threshold now
  applies to billable-equivalent tokens — uncached input plus output; cached input is
  excluded — and the threshold setting in the GUI says so. A session baseline stores the
  per-field counts (`input`, `output`, `cache_read`, `calls`); a tokens-only baseline (an
  older browser) shows the session total only until the next session begins, and a backend
  without the cache fields falls back to today's single total. Restart detection covers the
  new fields.
