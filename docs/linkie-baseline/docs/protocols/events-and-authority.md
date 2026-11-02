# Events, authority and failure semantics

**Status: proposed architecture, not accepted or implemented.** No migration or implementation is authorized by this document.

- Apps report observations; authorized actors decide actions. App traffic enters
  one authenticated public event-ingress contract. No hidden side-door writes.
- Record ingress before routing. Fan-out copies authorized events; it does not
  divert them away from memory intake. Fast delivery is not semantic acceptance.
- Commit each owner's change and its outgoing publication intent atomically.
  Specify deduplication keys, ordering scope, cursor retention, replay and recovery.
  Design for duplicate delivery; do not claim network-wide exactly-once execution.
- Command delivery requires current authorization. Intent, dispatch receipt,
  execution result and verified act completion remain distinct records.
- Revocation cannot wait for semantic ingestion. Stale epochs/revisions cannot
  authorize new work; a stop request is not proof that an executor has stopped.
- Revalidate the relevant read set and permissions before acting. Negative search
  conclusions depend on the searched set, not just the returned entry versions.
- One retry owner per operation level; distinguish transport retries from workflow
  retries. Bound deadlines and budgets, propagate cancellation, reconcile ambiguous
  effects instead of blindly resending. Unknown outcomes remain unknown.
- Propagate sensitivity through derived content and provenance; enforce read scope
  and model clearance at the actual boundaries. User-pinned policy is not learned away.
- Preserve provenance for beliefs, acts and commands. Never emit raw model
  self-confidence as calibrated command confidence.
