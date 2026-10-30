A situation the model leaves without an `until` now gets the Core's default end, a week on
(`DEFAULT_SITUATION_TTL`, `core/ingestor/applying.py`). The spec says every situation carries an
`until` and that only `until` lets one leave the surfaces (§2, §9), yet nothing filled the gap when
an answer left it out: the entry stayed forever, outside every trim and the exit check. The Core now
sets the default itself (rule 4: an `until` is attention, not truth) on each situation a pass
creates or changes and leaves open, including a profile entry promoted to a situation. Held work
(rule 9) and an app's own record (rule 10) keep their own end, and the model's own `until` always
stands over the default. On the owner's install on 2026-10-29 that gap was small — 7 of 385 active
situations had no `until`, all of them facts — so this closes a leak rather than shrinking the
surface: the mass is app records (36) that only their apps may end, and shorter Core horizons
would not move it.

The spec's entry table and §9 say so too, and six offline tests cover the default, the model's own
`until`, an app's record, the promoted entry, a commitment the user stated, and a model's own end
clearing the Core's mark.

The Core marks the end it sets `until_default` (`surface/entry.py`), and rule 16 skips a marked end
in both of its comparisons (`core/commander/plan_check.py`): the uncovered commitment and the plan
whose next step falls after the entry ends. Without the mark, a commitment the user stated and left
undated got a week from the Core, and the check read that week as the user's deadline — reporting
it uncovered on the very pass that created it, which woke the Commander a second time and issued
the same command again (the wake test in `tests/api/test_mission_effect_provenance.py` read two
commands where it asserts one). A real `set_until` clears the mark; a move to profile drops the end
and the mark, while a `set_tier` that leaves the entry a situation keeps both, so only the Core's
own attention default is ever skipped.

Rule 20 (#1318) lands a record whose every binding application was dropped, and those results now
go through the same default pass (its held entry keeps rule 9's end). Situations already open when
this reaches a store are covered once at start by `core/facade/default_until.py`: a
`migrations/default-until-v1` marker, one decision, each entry with its `until` timer, a minute
apart in `first_seen` order so the exit check does not see them all at once. The backfill moves no
`last_changed` — the end is the Core's attention, not an edit to what the entry claims — so rule 16
never reports a backfilled situation as changed after its plan and due again.

Every situation with an `until` arms a `until` timer, so a pass that now ends a situation it would
have left open also commits one. `tests/runtime/helpers.build_runtime` therefore always sleeps
timers on a `ParkingSleep` — the sleeper the bootstrap wires — instead of opting in per test: a
timer waiting for its deadline is idle to `settle` there too, as it is in the server. Without it,
every runtime test whose model answer left a situation open saw `settle` as busy for the whole of
its timeout.
