- 2026-10-24 — **A CLI engine's own failure reason stays on its card (#1354)**: the 1-second
  login-status probe no longer turns a failure the CLI explained (a usage limit, an outage) back
  into connected; it stays `failing` with that detail until a real ask or **Test** succeeds. A
  failure without a reason still recovers on a logged-in probe, and a logout or missing CLI still
  overrides (#376, #536).
