- 2026-10-26 — **What is now true (#807)**: the JiuwenSwarm tool-enforcement evidence is bound to
  the exchange it measures. `tool_attempt` takes the expected JSON-RPC request id and A2A context
  and, through `task_of` (shared with `parse_final_response`), rejects a reply to another request,
  a missing task id and any task that is not `TASK_STATE_COMPLETED` before reading a marker; the
  live bait now passes the ids it built. A denial in a partial, failed or unrelated reply raises
  instead of counting as `refused`, so a `refused` bait is evidence about the request it answers and
  nothing else. New offline regressions cover identity, working/failed/cancelled tasks, a missing
  status and the recorded live failure fixture, and the live module re-ran green against the pinned
  v0.2.7 gateway, still classifying the bait `refused`.
