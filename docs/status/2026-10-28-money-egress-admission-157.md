- 2026-10-28 — **What is now true (#157)**: a paid S2 call is reserved before it is sent, and the cap
  the Core asked for is held rather than hoped for. The owner sets `PPMA_MONEY_DAILY_CEILING_USD`
  and `PPMA_MONEY_ATTEMPT_CEILING_USD` (both, or the build fails); a live run with a data directory
  then opens the Stage-A SQLite ledger and every engine call goes through `MoneyAgent` under the
  call policy, so each *physical* attempt — a retry included — reserves its attempt ceiling in
  micro-USD under the Space/day and Dispatch ceilings before egress; `mission_harness` takes the
  reservation as `admit`, applied *under* its call policy, so the `--agent claude-code` dispatch
  fallback reserves per attempt too instead of letting a retry ride the first hold (#1793 F1). The
  harness stamps the terms
  on the ask (`AskRequest.money`): the Core's `DispatchEnvelope.space` and dispatch id are the
  ledger's keys and the Core's own `budget.max_cost_usd` is the dispatch ceiling. The durable
  settlement rules are the ledger's: a reported cost settles it (a confirmed zero included), a
  proven-unsent attempt is released, and anything else — a failure after some calls, an
  unreported cost, a cancellation, a crash — keeps the full reservation across restarts. B3's
  pre-egress refusal now lifts exactly where B2 admitted the attempt **and one ask spends at most
  one provider request**: `refuse_unverified_hard_cost` takes the adapter's own
  `bounded_attempt`, true only for the OpenAI-compatible client, so a deployment that configures
  no policy still refuses every capped live call instead of sending money nobody holds. The CLI
  adapters (claude-code with tools, codex, opencode) and the JiuwenSwarm A2A adapter keep
  refusing a held cap: one of their asks can issue an unbounded number of internal paid calls —
  and codex/opencode report no cost — so the attempt ceiling bounds nothing (#1793 F6).
