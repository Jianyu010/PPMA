- 2026-10-21 — **Gmail and Calendar import again after a move to another install (#1060)**: both
  connectors register an `on_new_install` hook that clears the old install's cursor and every
  seen/thread/holder/write table inside the SDK's switch transaction, so the next sync is a first
  import again; a sync that overlapped the switch is discarded by a generation guard.
