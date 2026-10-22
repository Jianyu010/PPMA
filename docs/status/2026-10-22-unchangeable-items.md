- 2026-10-22 — **Read-only calendar items are planned around (#1092)**: an `eventkit` event
  outside PPMA's own calendar now reaches its entry with the plain fact that PPMA can read but not
  change it and `changeable: false` in its data; the Commander is told never to issue
  `move_block`/`remove_block` for such an item or offer it as a `ui.ask` option, and a
  deterministic guard drops either with the reason, leaving `eventkit.add_block` and the user's
  own edit as the way forward.
