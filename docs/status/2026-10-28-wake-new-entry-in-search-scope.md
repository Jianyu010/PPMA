- 2026-10-28 — **What is now true (#1767)**: a wake whose search would now find an entry it could
  not read no longer publishes a conclusion drawn from the smaller read set (A22). `relied_on` only
  holds entries the decision cited, and a review cannot cite an entry that did not exist when it
  was written, so a "nothing conflicts" answer reached before a contradicting entry arrived used to
  commit unchanged. `Wake._entry_appeared` closes that: before committing, the wake looks for an
  entry that appeared since it read the space and asks again if its own search would now find it —
  the same §5.1 rule 4 lexical test `search_entries` applies (`entry_tokens` against the wake's
  words), so a new entry joins the read set exactly when a search made now would have returned it.
  The scope is deliberately the search's and not the surface's: the set-wide version the handoff
  allows as a first cut was implemented first and measured, and it reruns against intake that has
  nothing to do with the wake — `tests/api/test_core_rules.py::test_rule_1…` lost the mission
  dispatch it used to commit, because that wake's reruns never found a still surface, and a wake
  that runs out of `RERUNS` consumes its records and publishes nothing. A new entry can only enter
  the read set by lexical closeness anyway: the other three §5.1 steps match on an ID, a handle or a
  link that an entry appearing just now cannot have. `tests/core/facade/test_wake_reruns.py` pins
  both directions — the contradicting entry reruns the ask and the stale "no conflict" is not the
  committed rationale, and a new entry sharing no word with the wake costs no second ask. Worth
  knowing rather than leaving implicit: `woke_by.text` is empty for timer and outcome wakes, so for
  those the check never fires — correctly, because such a wake's search names only IDs and a new
  entry cannot match one, not because nothing looked.
