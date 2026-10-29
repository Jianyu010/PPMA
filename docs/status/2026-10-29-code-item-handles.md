- 2026-10-29 — **A repository item keeps one surface entry (#1279)**: the `code` connector's
  GitHub events now carry the item's own id, `<owner/name>#<number>` (ADR-0046 point 2), so the
  Core attaches an app handle for it to the entry the report landed on. A later event about the
  same issue or pull request then takes the Core's existing update path — `replace` for a
  situation — instead of adding a second entry, so the surface keeps one line per item rather
  than one per event. The fold needs no new Core rule: it is the handle rule the other apps
  already use (#697), which the connector did not satisfy because its payload named `repo` and
  `number` but no `id`. Local-repository events (commits, branch switches, merges) still name no
  item and are unchanged, and an item the model files under another category keeps its own entry
  as before.
