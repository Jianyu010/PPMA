- 2026-10-22 — **The gate retries every GraphQL read and lists open PRs once per run (#1218)**:
  `scripts/ci_gate.py`'s `_graphql_is_read` treats a document as a read after stripping leading
  whitespace and `#` comment lines, so an anonymous `{ viewer { login } }` POST is retried on a
  transient 5xx like any `query`; `open_pulls_with_head` caches its `/pulls?state=open` fallback
  listing on the GitHub instance, so one run reuses it however many commits lose the cheap
  `/commits/{sha}/pulls` route; the check after a success write still lists afresh
  (`fresh=True`), since a PR may have opened meanwhile.
