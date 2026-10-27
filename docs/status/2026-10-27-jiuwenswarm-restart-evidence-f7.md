# 2026-10-27 — JiuwenSwarm restart evidence verdict must fail closed (#807)

The operator-side restart acceptance report added by #1563 must agree with the actual live assertion: a claim that a pinned v0.2.7 task was lost is confirmed only when the post-restart context listing is explicitly `empty` and `GetTask` for the same task returns `remote-error`.

Previously, any listing other than `task-listed`, including `unreachable`, `malformed`, or `remote-error`, could be rendered as a positive match. These cases now report **does not match**, and deterministic zero-network tests inspect the written Markdown report for all three unreadable outcomes. This is report-evidence hardening, **not** a new live run, a claim that cancellation stops remote work, or proof of universal server-side no-effects enforcement. The #807 acceptance boxes remain open until fully verified.
