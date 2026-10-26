- 2026-10-26 — **What is now true (#807)**: a JiuwenSwarm task can be observed while it is pending,
  and a cancel has been measured rather than assumed. `jiuwenswarm_tasks` builds `ListTasks`,
  `GetTask` and `CancelTask` requests and binds every reply to the A2A context PPMA created and to
  the task id it asked for — an unfiltered listing returns other callers' tasks, so a task of
  another context is a permanent error. Live against the pinned v0.2.7 gateway: a running send is
  listable as
  `TASK_STATE_WORKING` within a second, `CancelTask` is answered yet the task stays working and is
  never `TASK_STATE_CANCELED`, and an unknown task id is a remote error. The two measured replies
  are committed as sanitized fixtures — state only, no prompt and no id — which the offline tests
  parse through the same reader. Recovery after a restart is the only negative path still without
  live evidence.
