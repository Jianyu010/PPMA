- 2026-10-26 — **The scenario schema closes four gaps from #1495's review (#1506)**: an
  unhashable `restart.signal` or `engine.set` (a list or mapping where a name belongs) is now a
  shape error instead of a `TypeError` escaping `load_reservoir`; `validate_predicate` checks the
  kind at every level against one `PREDICATE_KINDS` set, now defined in `shapes.py` and imported
  by `schema.py`, so a wrapper cannot smuggle in an unknown kind or a malformed one — `absent`
  must wrap exactly one predicate and `order` needs a one-predicate `before` and `after`, inside
  `wait.until` too; a `floor: manual` scenario is no longer met by an automated case (spec §11.1
  item 4), failing offline and naming the case until `case.md` cases load in #1291; and spec §12
  names the five families `schema.FAMILIES` accepts ahead of their seeds (`desktop`, `contract`,
  `runtime`, `data`, `trace`, catalogue §3). Each has a test in `tests/scenarios/test_schema.py`.
