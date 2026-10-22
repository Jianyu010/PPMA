- 2026-10-22 — **A user's request to stop hearing about app events sets a real filter (#1116)**:
  on a request or answer, the Commander installs an intake filter with `requested: true`
  (ADR-0042 Amendment 1): no root, `app:*` allowed, exceptions such as
  `code:*|label=nightly-failure`. It is pinned (only the user's word lifts it), has no probe,
  shows as `set_by: user` in `FILTERS` and `GET /_local/filters`, and the Core tells the user
  what it will no longer and will still tell them. `code` events now carry `labels`.
