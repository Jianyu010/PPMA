- 2026-10-27 — **The desktop app announces what needs the owner beyond feed items (#919)**:
  `desktop/attention.js` reads the same `/_local` sources as the page's cards (`blocks.js`) every
  15 s and shows one banner when *PPMA set some things aside* (an engine is not cleared, so PPMA
  stopped reading those events and imports) or *Read missed app events / these imports again?*
  first appears, or its count at least doubles and grows by 10; a failed read changes nothing,
  and what was announced survives a restart (`attention-seen.json`). A click opens PPMA at the
  card. `POST /_local/interruptions/poll` now also lists the inbox's `answer` items, unbudgeted,
  and the desktop announces PPMA's reply to the owner's request once, only while its window is
  not focused and only within 10 minutes of the reply.
