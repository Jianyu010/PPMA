- 2026-10-23 — **E2E evidence redaction closes its remaining escapes (#988)**: a quoted value
  that ends in an escaped backslash is redacted instead of published; run-together and
  environment spellings (`PASSWD`, `PASSPHRASE`, `PGPASSWORD`, `MYSQL_PWD`, `DB_PASS`,
  `AWS_ACCESS_KEY_ID`, `accessKeyId`) count as credentials; an `Authorization` header printed as
  a tuple/list or a bare `Bearer` token is redacted, while `monkey`, `keyboard` and `tokenizer`
  stay readable; a non-sensitive quoted pair earlier on a line no longer hides a later credential,
  the recursion depth no longer decides whether one is published, an unquoted value is redacted to
  the end of its line and a private-key block is redacted whole; the source digest ignores
  `__pycache__`, `.pyc` and other local caches, so one commit digests the same in a fresh tarball
  and a warmed checkout; and a malformed model-gateway reply becomes `BLOCKED` instead of crashing
  the coordinator.
