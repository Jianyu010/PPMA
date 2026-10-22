- 2026-10-22 — **Evidence redaction and receipt binding are stricter (#988)**: the published log
  and soak report now redact compound credential keys (`auth_header`, `token_value`,
  `password_hash`, `secrets`, `tokens`), quoted values that contain spaces, and any URL scheme's
  userinfo, while whole words such as `tokenizer` stay readable; a receipt verifies against its
  issue and route, so one lane's PASS is never another's evidence; and the bootstrap fallback
  keeps working on an executor whose system Python is 3.10.
