- 2026-10-27 — **The Commander can name an Obsidian vault (#1691)**: with writes enabled the
  Obsidian connector's `create_note` and `update_note` list the selected vaults as
  `label = vault_id` in their description and as an `enum`, `vault_id` may be omitted when one
  vault is selected and a label is accepted in its place, and every `obsidian.note_*` event
  carries `vault_label`. Before, the id was an opaque digest the model was never told, so a note
  request ended in PPMA asking the owner which vault to use instead of writing.
