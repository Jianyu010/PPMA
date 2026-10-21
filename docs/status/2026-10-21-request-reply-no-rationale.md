- 2026-10-21 — **A request gets the action or a question, never PPMA's reasoning (#1008)**: the
  live request test got a `ui.notify` "Request received" whose body was the Commander's review
  ("Nothing else is open, so no dispatch or plan is needed"): the model issued nothing for the
  request and rule 2's fallback sent the review as the answer. The fallback now writes its own
  words ("About your request": looking into it, or could not act yet), never the review, and
  adds nothing when the requesting app's own tool answered (`diet.suggest_meal` in diet). The
  decide framing says a `user_request` is answered in the decision: the action, a sensible value
  from the request, or a `ui.ask` for the one missing input; `review` is never shown to the user.
  The live test now requires `diet.suggest_meal` or `ui.ask`. No contract change.
