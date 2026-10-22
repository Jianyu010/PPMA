- 2026-10-22 — **The home orbit's moving dots follow real traffic (#1137)**: a dot now travels
  out to an app only when PPMA has issued it a command, and one travels back only when an event
  from it has been recorded, so a link with nothing happening shows none instead of the old
  always-on, one-way shimmer. The `Liveness` observer projects each app's newest traffic stamps
  (`last_event_at`, `last_command_at`) from the ledger — a command counts as outbound traffic,
  an event from a non-PPMA source as inbound, and PPMA's own records (stream status, trigger
  failures) count as neither — and the local apps seam overlays them onto the card beside
  `last_seen_at`. The orbit fires one dot per newly seen stamp per direction (first sight is
  history, not traffic; reduced motion keeps the line still), its poll dropped from 10s to 2.5s
  so a dot lands soon after the traffic it stands for, and the poll's dedupe key carries the
  stamps so a traffic-only change still redraws. The bridge's own cards keep reporting metadata
  only, and a preview or sample home shows no fake traffic. A degraded ledger read serves the
  bridge's stamp-less card, which the orbit treats as "unknown", not "no traffic": it fires
  nothing and the last known stamps stand, so a hiccup or its recovery never animates a quiet
  link, and only the newest poll's answer may draw — a refresh is in flight on the timer and
  on ``ppma:apps-changed`` at once, and an older answer landing late (success or failure, a
  sequence token makes each a no-op) would regress the stamps into duplicate dots or flip a
  still-loading home to its empty state (PR review F1, F2, F4). The card carries
  ``traffic_known`` so the orbit can tell the two apart: an overlaid card's stamps are the
  ledger's truth even when null, which seeds a quiet app's baseline — its first message is a
  delta and fires a dot, where before it was swallowed as first sight (PR review F3). Only a
  card the ledger vouches for may fire a dot at all, and only a command PPMA itself issued
  counts as outbound traffic — another source's command record is not PPMA sending (PR review
  F5, F6). A refresh already in flight is not started again: a /_local/apps slower than the
  poll interval would otherwise always answer stale and the orbit would never draw — the
  request asked for while one runs is remembered and replayed when that one finishes, so a
  ``ppma:apps-changed`` during a poll redraws at once instead of waiting for the next tick
  (PR review F7, F8), and each poll is bounded by a ten-second abort timeout threaded
  through the client's list read, so one request that never settles cannot stop the page
  polling (PR review F9). A timed-out poll is cancellation, not "PPMA is not reachable": the
  client rethrows a TimeoutError like an AbortError, so a slow read keeps the orbit's last
  cards instead of flipping the page to its preview sample apps, and the bound exists even in
  a browser without ``AbortSignal.timeout`` (a plain controller aborted on a timer stands in)
  (PR review F10). A timer tick that lands while a poll runs is dropped rather than replayed —
  the running poll's answer is drawn and the next tick reads again — so a slow ``/_local/apps``
  keeps the poll's 2.5 s cadence instead of running back-to-back; only a
  ``ppma:apps-changed`` is remembered and replayed (PR review F11).
