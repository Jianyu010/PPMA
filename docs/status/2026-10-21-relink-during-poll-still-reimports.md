- 2026-10-21 — **A relink during a poll still reimports (#630)**: the `on_new_install` hooks no
  longer lose a history reimport to a poll that is mid-read — the code connector bumps its
  existing generation counter and the eventkit and outlook connectors gained one their `sync`
  checks like the existing `writes` check, so an in-flight poll discards its result instead of
  committing `first=False`/`imported=True` over the reset. Each hook only writes the reset inside
  the install-switch transaction and marks it pending; the next poll re-reads the saved state, so
  a switch that rolls back after the hook leaves memory and the database as they were.
