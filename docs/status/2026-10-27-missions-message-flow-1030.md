- 2026-10-27 — **The mission path is on the architecture map (#1030)**: `system-map.svg` gained a
  second panel that follows one trigger into a running mission, which is #1030's diagram item. It
  shows the Worker as the task state of record with `task_manager` reading as its cache, names the
  rule source subscriptions were missing — Core commits a mission's routes the way it commits
  filters, and both reach the ingress on one committed channel — and draws fan-out as a copy that
  still continues to the IntakeFilter and the Core. The colliding boxes are renamed for their jobs:
  Missions mailbox and Core facade (both read "proxy"), Missions lifecycle (read "runtime", next to
  the Runtime component). `ARCHITECTURE.md` §2 and the README say what the second panel adds.
