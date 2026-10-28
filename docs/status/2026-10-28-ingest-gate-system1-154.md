- 2026-10-28 — **What is now true (#154)**: the Ingestor's gate is System-1 work. `service_class`
  still calls a closed-option ask System 1, and now also calls System 1 every task `SYSTEM1_TASKS`
  names, whatever shape it answers in — today the gate alone, because an event is held until its
  verdict arrives. The gate keeps its JSON answer (`verdict`, `categories`, `reason`, `fast`), so
  the categories it names still build the extract ask, the early wake still applies, attachments
  and the trust retry are unchanged, and no scripted gate answer in the suite had to move. What
  changes is the lane: a gate ask is answered on the runtime's System-1 slot when one is
  connected (falling back to main as before), takes the next free pool slot ahead of queued
  System-2 work instead of the System-2 share, and is counted under
  `inference.classes.system1` in `/_local/status`. Nothing else moved: what a missed deadline
  means, and what the Core does about it, stay the Core's (ADR-0028 §7). Tests pin the
  classification in both spellings of the task name, the ingest asks that are *not* listed as
  System 2, the pool lane ahead of a queued extraction, the runtime slot, and the tally row.
