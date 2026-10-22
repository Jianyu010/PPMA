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
  link (PR review F1). Only the newest poll's answer may draw — a refresh is in flight on the
  timer and on ``ppma:apps-changed`` at once, and an older answer landing late would regress
  the stamps into duplicate dots, so a sequence token makes it a no-op (PR review F2).
