- 2026-10-28 — **One item, one entry, when its app says what changed (#697)**: a model's creation
  about an item whose app handle an active entry already holds, and which does not restate that
  entry, now updates it instead of adding a second entry for one item: `replace` overwrites a
  situation's claim in place, `supersede` retires a profile entry into the new one. Narrow on
  purpose — only the app's own attested record, only the record's category and the tier its
  creation would have had, and never with a link or a contradiction (rule 11 keeps both entries
  to mark the challenge). Adding is still never refused (#953), and such a creation no longer
  counts in `model_created`, so the `new_share` the surface reports stays about the model's own
  admission decisions.
