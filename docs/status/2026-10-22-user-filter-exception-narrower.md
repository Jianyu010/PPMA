- 2026-10-22 — **A user's filter refuses an exception that covers its whole match (#1130)**: an
  install such as `code:code.pr_updated` except `code:*` is unmet with the reason, so the Core no
  longer tells the user events are off while the filter holds nothing; narrower exceptions such as
  `code:*|label=nightly-failure` still install (ADR-0042 Amendment 1, point 1).
