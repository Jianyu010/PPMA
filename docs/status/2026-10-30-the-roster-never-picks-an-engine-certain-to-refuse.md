- 2026-10-30 — **The roster never picks an engine that is certain to refuse a capped dispatch
  (#2118)**: with a hard cost ceiling on the dispatch (`Budget.max_cost_usd`, the conservative form
  the Core uses for an unattended Worker), a `claude-code` slot was chosen ahead of a money-termed
  `openai` slot and refused the ask before sending, which the harness then reported as a model
  failure against an engine that was never asked. The roster now reads the same fact the adapters
  state at their own edge — only an `openai` slot bounds what one attempt is billed — and drops a
  candidate that cannot honour the ceiling before the choice, together with one whose ask would
  carry no ledger terms at all (`MoneyPolicy` configured and the dispatch's Space named, the same
  question the harness asks when it builds the ask). When nothing checked in can serve, the result
  is `BUDGET_EXCEEDED` naming the reason, nothing is sent, and the Core's rule-based fallback
  decides; `capabilities()` says so too, so a ceiling no engine can honour is visible before a
  mission is started. Without a ceiling the choice is unchanged, the text-only A2A route keeps its
  #807 behaviour, and `refuse_unverified_hard_cost` still stands as the ADR-0028 B2 guarantee.
  The refusal asks exactly what the choice asks (review F1): the checked-in, available, cleared,
  known-kind set is computed once and shared, so a slot `choose` would have discarded cannot keep
  a capped dispatch from being refused, and an engine uncleared for the dispatch's sensitivity is
  a trust decision the fallback answers rather than a cost refusal it is blamed for.
