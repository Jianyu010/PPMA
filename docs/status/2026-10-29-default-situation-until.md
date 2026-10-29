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

The spec's entry table and §9 say so too, and four offline tests cover the default, the model's own
`until`, an app's record, and the promoted entry.

Every situation with an `until` arms a `until` timer, so a pass that now ends a situation it would
have left open also commits one. `tests/runtime/helpers.build_runtime` therefore always sleeps
timers on a `ParkingSleep` — the sleeper the bootstrap wires — instead of opting in per test: a
timer waiting for its deadline is idle to `settle` there too, as it is in the server. Without it,
every runtime test whose model answer left a situation open saw `settle` as busy for the whole of
its timeout.
