- 2026-10-28 — **What is now true (#774, #1809)**: an app's event is attributed to the mission
  effect it answers, and the verdict is on the effect's own record. A command issued on a
  mission's report (or by a plan installed on one) writes `surface/effects/<command_id>` with its
  target, type, `proposed_by`, `issued_at`, `window_ends_at` and the item ids its args name; the
  command's `command.outcome` adds the ids its `result` names, whatever the connector's key
  (`id`, `upstream_id`). An app event naming one of those ids inside `EFFECT_WINDOW` (one Core
  constant, 7 days) confirms the effect, and a removal report naming it contradicts — the later
  verdict stands and every matching event stays as evidence; an event past the window is evidence
  for nothing. Silence is not recorded by a timer: `window_ends_at` is on the record, so
  `effects.verdict_at` reads "unconfirmed" from it wherever the ledger is read, after a restart
  too, and an effect is never contradicted by silence. Effects are written only for work a
  mission proposed, nothing renders them, and their records are not a surface wake prefix, so no
  prompt or wake behaviour changes. The mission review reading these verdicts is #1810.
