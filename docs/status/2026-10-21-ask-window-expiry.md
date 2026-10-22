- 2026-10-21 — **An unattended question window goes away by itself (#1043)**: a desktop question
  window with no interaction closes after 3 minutes (`PPMA_ASK_IDLE_MS`) — neither a dismissal
  nor *Ask me later*: the question stays pending in the feed, answerable there, and its window
  never opens again; typed-but-unsent text keeps it open. Every window also closes at its
  question's `expires_at` (the feed item now carries it) even while the feed cannot be read, and
  the Core caps a Commander-set `ui.ask` deadline at the expiry policy's lifetime (ADR-0038
  Amendment 2).
