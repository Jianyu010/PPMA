- 2026-10-23 — **A route that matches an already-registered event widens that input safely (#1328)**:
  The pending send stays one row with one id, but everything that names it now agrees. The lookup
  is keyed by task as well as input, because the outbox key omits the task: two tasks whose routes
  match one event have two rows that a task-blind lookup cannot tell apart, and rewriting the wrong
  one would leave the task that needed the new route refused at egress while the other task's send
  lost the route id it was checked by. The row's body is re-rendered with the widened route set
  (and its digest recomputed), since the Host delivers the body and a Mission reads its provenance
  from it. Egress now rechecks a send that names several routes — the shape a shared input has,
  which no single route id can name — by requiring at least one named route to still be delivering,
  so withdrawing every authorizing route refuses the send instead of sending it unexamined. Only a
  send that has not left yet is widened: once ``sent_at`` is set the bytes may already be with the
  Host, so re-rendering the same message id would deliver a second, different body under an id its
  reader already saw, and the retry ladder keeps the original instead. A send that was blocked
  before it ever left is revived by a route that covers the event, because the block was an
  authorization answer, not an outcome, and the new route is a new answer. The outbox is indexed
  once per pass rather than once per widened event, and a registration round wakes the sender from
  inside itself as soon as it commits an intent, so a later pass failing in the same space cannot
  swallow the wake for a send that already exists. The open-input cap bounds what a pass may
  materialize, not what it may read: a task sitting at its cap still scans its batch, because the
  widening and the revival above spend no room, and a batch stops at the first event the cap cannot
  admit, so its cursor advances only over the entries it actually took. Without that, the state that
  needed the repair — a full cap of open inputs whose sends were all blocked — was the state that
  made the repair impossible.
