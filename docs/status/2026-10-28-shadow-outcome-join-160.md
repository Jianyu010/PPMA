- 2026-10-28 — **What is now true (#160)**: a shadow run's question carries the Core's own name for
  the thing it is about, and the outcome that settles that thing joins it. `Asks.json` takes a
  `correlation` — the event a gate question asks about, the entry an exit check asks about — and
  `AskRequest.correlation`, opaque to HyperAgent and never sent to an engine, lands on the
  `ShadowRecord`, so a re-run of a take keeps the name it had. The Core's `command.outcome` handler
  offers the outcome under every name its command answers to — the command's own entry, the
  decision that issued it, the events that decision woke on and the entries the command serves
  (`note_outcome`) — and
  `ShadowLog.attach_outcomes` / `SqliteShadowLog` join every question recorded under one. Joining by
  the decision the command record names alone was not enough: a command is issued by a later
  Commander decision than the ingest decision whose gate question was shadowed, so the event the
  decision woke on is the link that actually exists. A joiner that fails is swallowed — an unjoined
  label is a smaller loss than a failed outcome — and nothing joins when shadowing is off.
- 2026-10-28 — **A question is its content, not the clock reading it (#160)**: `question_id` moved
  from the adapter into the ports, where the Core and the adapter share one definition, and it now
  hashes only what the same question keeps across two runs of one event. The `NOW` block and the
  zone note `asking.in_user_zone` appends to the instructions are the deployment's clock, so a
  re-asked event produced a new id, a new sample draw and a stale record whose outcome never
  arrived; the instructions themselves are the task's framing, which the task already names.
