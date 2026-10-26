# #1284 — staged D8 Weekly three-repeat execution (2026-10-26)

This PR extends the already-merged report-only SHA-pinned Weekly lane (#1460/#1473).
Owner #1283 D8 requires three attempts per applicable case and a bounded shared
Weekly call budget, initially 1,500 calls. Each attempt starts a fresh isolated
worker/data directory and produces a distinct redacted repeat index. A failed,
missing or unverified observation stops further paid attempts. The runner
pre-reserves the sum of all three case budgets before launching any child.

The Actions lane conservatively subtracts the separate soak and live ceilings
from `WEEKLY_MAX_CALLS` before admitting scenario execution; malformed,
overflow-sized or insufficient caps fail before model calls. This is **declared
budget admission only**, not authenticated per-physical-request accounting:
the entrypoint-supplied `calls_used` is untrusted. Every receipt remains
`BLOCKED` for promotion, with `weekly_checkpoint=NOT_AUTHORIZED` and
`stable_release=NOT_AUTHORIZED`. No tag/ref/release write or #527 gate change.

Until the #1286 stochastic vote and independent D9 hard-invariant evidence
are connected, the provisional execution stage deliberately requires all
three observations to succeed. It never votes away a failed hard assertion.
The owner-approved weekly >=1 vote rule must be implemented at the trusted
evaluation boundary, not inferred from these local observations.

Outstanding: real automated cases and authenticated Weekly PASS, exact-SHA
Actions Artifact verification, immutable checkpoint activation, safe pointer
semantics, Tuesday frozen candidate, #1288 manual/platform receipts, and
#527 Thursday/Friday binding. No real Weekly PASS or failing-candidate
zero-stable-tag audit is claimed here.
