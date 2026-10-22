- 2026-10-22 — **No notice claims an effect before it ran, and a failed user-chosen command is told (#1091)**:
  in a decision that issues an effect command, the Core withholds a model-written `ui.notify` or
  `ui.deliver_brief` about the same work, so a notice can say something is done only after its
  `command.outcome` says `executed`. When a command the user chose (its decision woke on an
  answered ask, `WorkRecord.answers_to`) comes back `failed` or `rejected`, the Core sends one
  plain-words `ui.notify` that names the user's own answer and the app, says the app did not confirm it and how to go on, even when
  `RECENT_FAILURES` keeps the model from asking again; a later command nobody chose is not told.
