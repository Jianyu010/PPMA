- 2026-10-27 — **Commander can inspect and control existing Missions (#1560, part of #1492)**:
  Enabled Missions supply a bounded, sensitivity-labelled context. The Commander proposes pause,
  resume or revoke; Core rechecks authority and commits the existing durable control/outbox with
  its decision. Inbox feedback distinguishes requested/refused controls from confirmed execution.
  Fast wakes and the default-off rollback path cannot issue lifecycle controls.
