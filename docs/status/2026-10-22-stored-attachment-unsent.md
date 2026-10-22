- 2026-10-22 — **A stored attachment refused before egress spends no call (#1085)**: a
  `files://` attachment whose file is gone or over the inline cap now raises `AttachmentError`
  with `calls = 0`, like the `data:` preflight failures in the same module. A capped take keeps
  the call it never sent, and a failed mission records no `sent_input` for a body the engine
  never received.
