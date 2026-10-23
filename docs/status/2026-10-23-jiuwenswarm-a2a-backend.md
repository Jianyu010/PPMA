- 2026-10-23 — **JiuwenSwarm is a selectable engine (#807)**: the main backend offers
  **JiuwenSwarm (A2A)** beside OpenAI and the CLIs. One `SendMessage` per ask, a fresh context
  per attempt, only the final `response` artifact read; the endpoint is owner-configured, the
  token lives in the OS keychain bound to that URL, and Save requires attesting a read-only or
  tools-disabled gateway with reasoning hidden. The dispatch roster runs the slot as a text-only
  `jiuwenswarm-a2a@main` engine and never sends it a tool scope or workspace. Health reads the
  Agent Card; Test connection makes one bounded synthetic ask. The pinned gateway's streamed
  reply (one part per token plus the assembled text) is reported once, and its recorded wire
  reply is an offline regression fixture. Live acceptance against a loopback gateway passed;
  task reconciliation and cancellation proof remain open. Review fixes the same day: the reply
  allowance follows the echoed request and measures only the artifacts; a picture, binary or URI
  attachment is refused before rendering; the roster also drops A2A for a stop condition or a
  hard token/cost budget; save refuses what the transport would refuse, without DNS; a draft
  probe matches the URL across every remembered keyed backend; and the in-flight ceiling is
  shared by the transport built for each send. Merged the same day as #1297.
