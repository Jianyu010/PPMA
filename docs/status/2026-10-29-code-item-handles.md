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
- 2026-10-29 — **A change held before the upgrade still names its item (#1279 review F3)**: the
  `ITEM` schema now requires the id, and the settler persists held changes across restarts. A
  change persisted by the version before this one names no id, so `Settler.load` backfills
  `<owner/name>#<number>` from the payload's `repo` and `number`. Without it, folding such a change
  after an upgrade would emit a report the connector's own schema rejects, losing up to `MAX_HOLD`
  of held activity for that item.
