- 2026-10-20 — **An ask can replay an ordered history (#913, part of #910)**: `AskRequest.history`
  holds `HistoryMessage`s (role, text, labels, sources); `openai_compat` sends each as its own
  chat message before the request's own, CLI agents join them into their prompt as
  `### HISTORY n (role)`, and the cassette key covers them. `DispatchEnvelope.transcript` is
  replayed by `MissionHarness` after the framing and effects, the newest input with `NOW` last.
  Engine and harness clearance count every message's labels (unstamped: every sensitive label).
  No caller sets a transcript yet; a request without history is byte-identical to before.
