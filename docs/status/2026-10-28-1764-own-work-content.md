- 2026-10-28 — **PPMA can claim work in the owner's own repositories (#1764)**: the copied-content
  check (#448) no longer reads the args of a claim or release of the target's own work (#791),
  and for any command it ignores the parts of work URIs the target app reported itself
  (`work_parts` in `core/flow/content.py`). The owner's GitHub handle inside
  `code://github/<handle>/…` no longer "copies" every health or financial entry that names it, so
  `code.claim_issue` is issued; a claim whose rationale copies a health entry is still withheld.
