- 2026-10-20 — **An SDK app can reset sensing state when linked to another PPMA (#554)**:
  pairing remembers the last PPMA URL across unlink, and an optional transactional
  `on_new_install` callback resets app-owned sensing state while the SDK drops the previous
  install's pending command records, outbox and stream cursor. Initial links and reconnects to
  the same URL preserve sensing data; a same-URL reinstall still needs a stable PPMA install id.
