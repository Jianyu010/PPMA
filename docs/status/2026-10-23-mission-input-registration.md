- 2026-10-23 — **A recorded event becomes mission input (#1030, #1328)**: A committed route now
  turns the ledger events it matches into durable task input. Recording a message only wakes a
  model-free pass, which reads each delivering route's committed cursor and writes, in one mission
  commit, the `MissionInput` per `(task, event, kind)`, the attempt's assignment and its
  `event.input` outbox intent; with no live attempt the input is recorded pending and nothing is
  sent, so a pause buffers input instead of racing a delivery. Dedupe is the composed key, so a
  restart, a retry or two overlapping routes converge on the same record.
