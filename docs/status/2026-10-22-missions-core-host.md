- 2026-10-22 — **Missions can talk to the Core (#1030)**: the version-0.1 message protocol and
  the Core/Host half behind it — mission tasks, scopes, routes decided by a deterministic
  subset proof, attempts, controls, input progress, decision requests and a durable outbox as
  Core records; one commit that writes a change and its receipt together; a model-free restart
  survey with one ordered resume commit; and the Host transport that bridges submissions, fans
  recorded envelopes out before the intake filter, and sends the outbox with a per-operation
  egress recheck, a 30 s retry ladder and a durable 120/hour budget. A control result only
  effects what it can prove, so a pause becomes `paused` only on a verified stop of an attempt
  that result names, and every record a message addresses must belong to the sending task, so no
  peer can write or resolve another task's attempt, input, control or route. A reused message id
  with different content is answered `idempotency_conflict` while the first receipt stands, a
  restart's resume commits the new execution pair it binds before anything is delivered, and the
  Host sends a message on the lane its work needs — `missions` for what commits with no engine,
  `background` for what may wait on one, so a parked report never holds a stop confirmation. The
  route-scan worker that copies ledger events to Missions is still to come.
