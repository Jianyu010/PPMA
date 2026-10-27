- 2026-10-27 — **A `limited` clearance reduces a command instead of holding it (#446)**: ADR-0033
  decision 9, the follow-up #137 proposed. A label the owner did not clear was all or nothing —
  the command was withheld whole (rule 13), so a health-derived calendar block could not even say
  when it was. `ClearanceLevel` gains `limited` as the additive enum value ADR-0024 allows
  (`contracts/ppma_contracts/flow.py`), and the check reduces instead of withholding when every
  uncleared pair of the command is `limited`: an argument whose JSON-Schema property declares
  `x-ppma-carries: time` or `title` is kept, and one declaring `value` — or declaring nothing at
  all — is dropped, so the hint fails closed and an app that says nothing keeps nothing. A
  required property that would be dropped holds the whole command, and so does any pair that is
  not `limited`: the reduction is never partial across pairs. Each reduction is a `flow_reduced`
  basis ref (`<label>/<target>`, the note naming what went, "removed notes"), so `explain` records
  what left with the command, and the reduced args are what the content check (rule 12) reads —
  a copied health text that was removed no longer counts as copy. Plan steps follow: a step the
  same rules reduce is reduced when it fires and again inside the commit of that fire, so a
  clearance or label that changes in between cannot widen it. The owner pins the level on the
  existing `PUT /v0/spaces/{space}/flow/clearances/{label}/{target}`; the ask-once choices of
  #286 ("Full / Times and titles only / Never") are not part of this change.
