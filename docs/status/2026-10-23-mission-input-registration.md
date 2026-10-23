- 2026-10-23 — **A recorded event becomes mission input (#1030, #1328)**: A committed route now
  turns the ledger events it matches into durable task input. Recording a message only wakes a
  model-free pass, which reads each delivering route's committed cursor and writes, in one mission
  commit, the `MissionInput` per `(task, event, kind)`, the attempt's assignment and its
  `event.input` outbox intent; with no live attempt the input is recorded pending and nothing is
  sent, so a pause buffers input instead of racing a delivery. Dedupe is the composed key, so a
  restart, a retry or two overlapping routes converge on the same record.
  The pass wakes the outbox drain after committing a send intent, since no doorbell rings for an
  event recorded before that intent existed; its per-task open-input budget is shared by every
  route of the task and a pass left with nothing to do because the cap is full reports the blocked
  backlog instead of reporting an idle scan. A route whose matcher requires flow labels — which no
  ledger event carries — is logged when its scan is created, so an authorized subscription that can
  never fire is not silent; one whose *exception* names labels is logged separately as too broad,
  because it does fire and its exception never subtracts.
