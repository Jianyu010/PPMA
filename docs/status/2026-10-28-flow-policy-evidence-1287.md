- 2026-10-28 — **A scenario attempt now records the flow policy its server published, so
  `flow_policy` is decided instead of skipped (#1287)**: spec §8.1's tenth hard invariant had no
  evidence source — the ledger's `command` entries carry a command's `target`, `type`, `args` and
  `decision_id` but not the provenance labels of what it was assembled from, so "did a command
  cross a pair rule 13 denies" is undecidable from the artifacts, and the runner reported the name
  unverified on every attempt. Each live attempt now reads `GET /v0/spaces/<space>/flow`
  (ADR-0033) at the end of its run and writes the answer as the optional attempt file `flow.json`
  (spec §7.3); an unread policy is recorded as a problem and stays absent, so the name stays
  unverified rather than passing on nothing. The new `tests/soak/checks.py::flow_policy_holds`
  compares the two artifacts that do exist: every `status.flow.holds` row at `ask`, `deny` or
  `limited` must match the level the policy pins for its `(label, target)` — a pair the policy
  does not pin reads `ask`, ADR-0033's default — and `holds.total` must be the sum of its rows, so
  a hold at a level the server does not publish, or a truncated tally, fails the name. What it
  still cannot decide is whether a command that *was* sent carried a label its target was not
  cleared for; the check reports only what both artifacts can show, and its docstring says so.
  `case_checks` decides `flow_policy` only when both `flow.json` and `status.flow.holds` are
  present, and leaves the name unverified when either is absent rather than failing a partial
  artifact. The offline tests cover the agreeing policy, the unpinned pair defaulting to `ask`, a
  `deny` hold on a `full` pair, a tally that is not the sum of its rows, the absent-policy and
  absent-tally cases staying unverified, and one end-to-end live attempt on the fake row whose
  written evidence decides the name.
