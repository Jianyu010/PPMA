# Status — 2026-11-04 — runtime outage, delivery, concurrency and engine-switch recovery (#2048)

- 2026-11-04 — **Weekly runtime-recovery rows extended (#2048)**: `runtime_entrypoint.py` grew
  the machinery the acceptance criteria still missed — task-scoped and retry_after-carrying
  transient faults, a permanent malformed-answer fault, a second scripted backend (another
  API kind, so the slot's `remembered` map holds both), `outcome` and `burst` steps, per-case
  Stage-A money ceilings, record/replay restarts, engine-view and queue-delay status
  evidence, and bounded (`op: <=|>=`) status predicates. Eleven new weekly fake-row cases
  across `runtime-engine-outage` (timeout retries, malformed-answer permanence),
  `runtime-delivery-recovery` (crash mid-review, outcome reconciliation across restarts —
  executed, duplicate, rejected, concurrency burst with recorded queue delay, kept money
  liabilities from unmeasured dispatch attempts, fail-closed replay) and the new
  `backends-switching` scenario (settings/key/trust memory across a mid-run switch, answers
  kept across two switches), plus one offline same-answer row in `backends-same-answer`.
  Live rows and trusted-main physical receipts for these edges remain with the cadence
  lanes; `tests/scenarios/coverage.yaml` does not exist yet — the cases register as required
  weekly rows when it lands.
