- 2026-10-22 — **A flood from one app no longer delays another (#1093)**: the lanes queue
  round-robin between source apps, so a mail or calendar event waits behind at most one event of a
  noisy app (`code.*` PR/CI traffic) instead of all of them. Live, the mail waited 10+ minutes.
