- 2026-10-28 — **A scenario attempt now records the flow policy its server published, so
  `flow_policy` is decided instead of skipped (#1287)**: spec §8.1's tenth hard invariant had no
  evidence source — the ledger's `command` entries carry a command's `target`, `type`, `args` and
  `decision_id` but not the provenance labels of what it was assembled from, so "did a command
  cross a pair rule 13 denies" is undecidable from the artifacts, and the runner reported the name
  unverified on every attempt. Each live attempt now reads `GET /v0/spaces/<space>/flow`
  (ADR-0033) at the end of its run and writes the answer as the optional attempt file `flow.json`
  (spec §7.3); the read is optional evidence, so a miss (a non-200, or a body that is not an
  object) is neither a driver problem nor a failed attempt — the policy stays absent and the name
  stays unverified rather than passing on nothing. The new `tests/soak/checks.py::flow_policy_holds`
  compares the two artifacts that do exist: every `status.flow.holds` row at `ask`, `deny` or
  `limited` must match the level the policy pins for its `(label, target)` — a pair the policy
  does not pin reads `ask`, ADR-0033's default — and `holds.total` and the sum of the level
  counts must both equal the sum of the rows, so a hold at a level the server does not publish,
  or a truncated tally, fails the name. A tally missing its `pairs` list, its `total` or a level
  count is not a tally that held nothing: the check fails closed on it and `case_checks` leaves
  the name unverified. What it still cannot decide is whether a command that *was* sent carried a
  label its target was not cleared for; the check reports only what both artifacts can show, and
  its docstring says so. `case_checks` decides `flow_policy` only when both a whole `flow.json`
  and a whole tally are present. The offline tests cover the agreeing policy, the unpinned pair
  defaulting to `ask`, a `deny` hold on a `full` pair, a tally (or level sum) that is not the sum
  of its rows, the absent-policy, absent-tally and partial-tally cases staying unverified, and one
  end-to-end live attempt on the fake row whose written evidence decides the name.
