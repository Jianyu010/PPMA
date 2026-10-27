- 2026-10-27 — **The mission path is on the architecture map (#1030)**: `system-map.svg` gained a
  second panel that follows one trigger into a running mission, which is #1030's diagram item. It
  names the rule source subscriptions were missing — Core commits a mission's routes the way it
  commits filters, both arrive on one committed channel, and the runtime applies them, routes at
  the doorbell scan and filters in the IntakeFilter — draws fan-out as a copy that still continues
  to the IntakeFilter and the Core, and carries controls out and reports back through the Missions
  mailbox rather than beside it. The task record stays in Core: the committed `MissionTask` owns
  lifecycle, epoch, revision, scopes and binding, and the Worker holds only the work checkpoint and
  transcript. The two boxes the plan called "proxy" are named for their jobs, Missions mailbox and
  Core facade. `ARCHITECTURE.md` §2 and the README say what the second panel adds.
