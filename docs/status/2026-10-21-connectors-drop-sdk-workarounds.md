- 2026-10-21 — **The connectors run on the App SDK without its old workarounds (#630)**: the
  eventkit, code and outlook connectors use the SDK's plain `ContractClient` (it skips an
  unreadable stream frame itself, #550), answer domain refusals with `Refused` so PPMA sees
  `rejected` instead of `failed` (#551/#898), and reset their sensing state through the SDK's
  `on_new_install` hook when linked to another PPMA (#554) instead of their own `linked_to`
  tracking. EventKit's writes stay `local_tool` (EventKit has no marker field a `reconcile()`
  hook could find a create by, #935), the code connector's GitHub writes stay `tool()` without
  reconcile hooks (a pending review's comments cannot be read back), and the per-connector
  confirmation loops stay (the SDK exposes `pending_confirmations()`/`confirm()` but no loop
  that asks, #552); eventkit's migration still records the earlier install's outcomes as
  terminal rows so a redelivered command cannot run twice.
