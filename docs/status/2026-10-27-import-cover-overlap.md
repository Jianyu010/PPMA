- 2026-10-27 — **Overlapping or mismatched import sessions no longer read as undecided (#1509)**:
  `tests/soak/ledger.py` `import_cover` keys open import sessions by `(app, import_id)`, so a
  second `import.started` from the same app keeps the first session's members and an
  `import.finished` with another `import_id` closes nothing; the soak's and D9's
  `events_decided` count an event covered when any of its sessions' finishes was decided.
