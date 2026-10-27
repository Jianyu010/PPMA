- 2026-10-28 — **What is now true (#160)**: a shadow run's question now carries the Core's own
  name for it. `Asks.json` takes a `correlation`, the gate passes the decision id it is answering
  for, and `AskRequest.correlation` — opaque to HyperAgent and never sent to an engine — lands on
  the `ShadowRecord`, so the outcome that arrives for that decision joins every question it asked
  (`ShadowLog.attach_outcomes`, `SqliteShadowLog` by correlation) long after the ask, and a re-run
  of a take keeps the name it had. The Core's `command.outcome` handler names the issuing decision
  from the command record and hands it to the shadow edge (`note_outcome`), which joins it and
  swallows a failing joiner: an unjoined label is a smaller loss than a failed outcome. Nothing
  joins when shadowing is off. `question_id` moved from the adapter into the ports, where the Core
  and the adapter share one definition of a question.
