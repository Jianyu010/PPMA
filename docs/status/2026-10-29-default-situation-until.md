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

The spec's entry table and §9 say so too, and five offline tests cover the default, the model's own
`until`, an app's record, the promoted entry, and the commitment left open.

One situation keeps its silence: a commitment the user stated. Rule 16 reads a commitment's
`until` as the deadline the user gave, so a default there would have the Core report a date the
user never said as covered by nothing — and, because the plan check writes a `plan_check` wake
for the gap, wake the Commander a second time on the very pass that created the entry, whose
answer issues the same command again (the wake test in `tests/api/test_mission_effect_provenance.py`
read two commands where it asserts one). The fix is the carve-out, not a change to rule 16: the
check is right that an `until` on a user's commitment is that user's deadline, and the Core has no
business putting one there. Every other situation — facts, episodes, decisions, an app's record —
still gets the default.

Every situation with an `until` arms a `until` timer, so a pass that now ends a situation it would
have left open also commits one. `tests/runtime/helpers.build_runtime` therefore always sleeps
timers on a `ParkingSleep` — the sleeper the bootstrap wires — instead of opting in per test: a
timer waiting for its deadline is idle to `settle` there too, as it is in the server. Without it,
every runtime test whose model answer left a situation open saw `settle` as busy for the whole of
its timeout.
