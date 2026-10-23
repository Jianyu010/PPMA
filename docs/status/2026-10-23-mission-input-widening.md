- 2026-10-23 — **A route that matches an already-registered event widens that input safely (#1328)**:
  The pending send stays one row with one id, but everything that names it now agrees. The lookup
  is keyed by task as well as input, because the outbox key omits the task: two tasks whose routes
  match one event have two rows that a task-blind lookup cannot tell apart, and rewriting the wrong
  one would leave the task that needed the new route refused at egress while the other task's send
  lost the route id it was checked by. The row's body is re-rendered with the widened route set
  (and its digest recomputed), since the Host delivers the body and a Mission reads its provenance
  from it. Egress now rechecks a send that names several routes — the shape a shared input has,
  which no single route id can name — by requiring at least one named route to still be delivering,
  so withdrawing every authorizing route refuses the send instead of sending it unexamined. The
  outbox is indexed once per pass rather than once per widened event, and the registration drain
  wakes the sender per space, so a later space failing cannot swallow the wake for an intent already
  committed.
