- 2026-10-22 — **Missions can talk to the Core (#1030)**: the version-0.1 message protocol and
  the Core/Host half behind it — mission tasks, scopes, routes decided by a deterministic
  subset proof, attempts, controls, input progress, decision requests and a durable outbox as
  Core records; one commit that writes a change and its receipt together; a model-free restart
  survey with one ordered resume commit; and the Host transport that bridges submissions, fans
  recorded envelopes out before the intake filter, and sends the outbox with a per-operation
  egress recheck, a 30 s retry ladder and a durable 120/hour budget. A control result only
  effects what it can prove, so a pause becomes `paused` only on a verified stop of an attempt
  that result names. The route-scan worker that copies ledger events to Missions is still to
  come.
