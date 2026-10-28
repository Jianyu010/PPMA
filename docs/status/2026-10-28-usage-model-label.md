- 2026-10-28 — **A spend says which model spent it, and `cost_usd: null` means "not measured"
  (#1840)**: the two aggregate usage sites now record the answering model. A Core ask writes
  `answer.provenance.model` onto its `adapter_aggregate` atom and a mission run writes
  `DispatchResult.provenance.model` onto its `external_aggregate` atom, so a `model_usage` line
  from a configured engine names the model instead of always reading `null`; the record layer
  hashes it to 16 hex as it already did for the transport observer's label, and a run that reported
  no model records `null` rather than an empty string. `cost_usd` is unchanged and stays what the
  engine itself reported: it is present when `cost_known` says the engine priced the call (a
  claude-code slot's `total_cost_usd` already lands there) and `null` when the engine reports
  tokens and no price (an OpenAI-compatible slot under a configured agent, an opaque harness).
  PPMA prices nothing — the HyperAgent never prices an attempt and the Core decides money
  (ADR-0028 §5) — so `null` is now documented as "not measured", not "free"
  (`docs/specs/internal-profiling.md` §6.1 rules 9–10). Nothing new identifies a user: a model
  label is a digest, never a provider display name.
