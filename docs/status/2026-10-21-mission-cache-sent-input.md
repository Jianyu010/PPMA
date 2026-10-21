- 2026-10-21 — **A follow-up mission's request extends the previous one verbatim (#1009)**:
  DeepSeek-V4.1-Flash caches whole earlier requests and hits only when a new request starts with
  an entire one, but a Worker's transcript kept a re-rendered `Mission:` summary instead of the
  body the harness sent, so every follow-up mission got 0 cached tokens. `DispatchResult` now
  carries `sent_input` — the exact text of the last user message of the mission's request (the
  rendered body, `NOW` included; `None` when not known, e.g. attachments or a recovered review) —
  set by `MissionHarness` on completed and post-request failures alike, and the Core's review
  appends it as the mission's INPUT message (same kind, labels and sources), so mission n+1's
  wire request extends mission n's byte for byte; with a transcript the answer schema rides in
  the stable instructions (`AskRequest.shape_in_instructions`) and the body closes with a short
  pointer to it, so a kept input is only the mission's own sections (ADR-0041 Amendment 1).
  Pending inputs that never ran keep the rendered text. No contract change.
