- 2026-10-26 — **JiuwenSwarm replies never surface tool traces (#807)**: against the pinned gateway
  a tool call lands in the `response` artifact as text (`[tool_call] bash`, `[tool_result:bash] …`,
  and `[PERMISSION_DENIED] Denied by rule: tools.bash` when the deployment denies it). The parser
  now drops those parts and refuses a reply that carries nothing else, so a denied tool call no
  longer appears in a mission report; the recorded wire reply is a new offline fixture. The same
  run showed the gateway strips each streamed part, so the assembled answer is now recognised even
  when whitespace between tokens is lost — before this, a multi-token Chinese answer was reported
  twice. Server-side enforcement is still the deployment's: this run's gateway denies `tools.bash`
  and `defaults.*`, which is evidence, not proof, and the remaining #807 acceptance items (error,
  pending/timeout, cancel, ambiguous submit, restart recovery) are still open.
