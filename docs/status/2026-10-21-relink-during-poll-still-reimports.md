- 2026-10-21 — **A relink during a poll still reimports (#630)**: the `on_new_install` hooks no
  longer lose a history reimport to a poll that is mid-read — the code connector bumps its
  existing generation counter and the eventkit and outlook connectors gained one their `sync`
  checks like the existing `writes` check, so an in-flight poll discards its result instead of
  committing `first=False`/`imported=True` over the reset. Each hook now builds the new state,
  writes it inside the install-switch transaction, and swaps it into memory only once the write
  succeeded, so a rolled-back switch can no longer leave memory out of step with the database.
