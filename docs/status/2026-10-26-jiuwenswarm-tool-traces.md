- 2026-10-26 — **JiuwenSwarm replies never surface tool traces (#807)**: against the pinned gateway
  a tool call lands in the `response` artifact as text (`[tool_call] bash`, `[tool_result:bash] …`,
  and `[PERMISSION_DENIED] Denied by rule: tools.bash` when the deployment denies it). The parser
  now drops those parts and refuses a reply that carries nothing else, so a denied tool call no
  longer appears in a mission report; the recorded wire reply is a new offline fixture. The same
  run showed the gateway strips each streamed part, so the assembled answer is now recognised even
  when whitespace between tokens is lost — before this, a multi-token Chinese answer was reported
  twice. Server-side enforcement is still the deployment's: this run's gateway denies `tools.bash`
  and `defaults.*`, which is evidence, not proof; a bounded tool bait now classifies the
  deployment's own tool events (`refused` / `not_refused` / `none`, skipping when no tool was
  attempted), so the claim can be re-measured rather than only re-asserted. Two failure paths are
  also measured live and saved (`tests/live/test_live_jiuwenswarm_negative.py`): a submission the
  gateway refuses comes back as a *successful* JSON-RPC reply carrying a `TASK_STATE_FAILED` task
  (`empty query`, no artifacts — the new `jiuwenswarm-failed-reply.json` fixture, refused as
  permanent), and a send the client stops waiting for is reported ambiguous after exactly one POST.
  In-flight cancel, a pending task and restart recovery remain open: the pinned release's task
  store is in memory and its `cancel` only marks the A2A task canceled.
