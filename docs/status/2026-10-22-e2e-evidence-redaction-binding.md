- 2026-10-22 — **Evidence redaction and receipt binding are stricter (#988)**: the published log
  and soak report now redact compound credential keys (`auth_header`, `token_value`,
  `password_hash`, `secrets`, `tokens`), quoted values that contain spaces, and any URL scheme's
  userinfo, while whole words such as `tokenizer` stay readable; a receipt verifies against its
  issue and route, so one lane's PASS is never another's evidence; and the bootstrap fallback
  keeps working on an executor whose system Python is 3.10.
- 2026-10-22 — **A credential inside a quoted value is still redacted, and the log tail is read
  under a lock (#988)**: `env="API_KEY=…"`, `detail='password=…'` and a URL query secret inside a
  quoted value of an ordinary key are redacted now that the quoted and plain passes run one after
  the other; and when the output stream never closes after the process is killed, the evidence
  step snapshots the tail it has under the drain lock instead of racing the abandoned thread.
  A credential nested in an ordinary key's value (`env=OPENAI_API_KEY=…`,
  `url=…?token=…`, `detail='password="…"'`, and the JSON-escaped `"API_KEY=\"…\""`) is redacted
  too: a value that is not itself a credential is searched in turn, innermost first. A pair
  written with JSON escapes (`{"headers": "{\"Authorization\": \"Bearer …\"}"}`) is found as
  well, so a serialized payload logged as a field does not publish its credential. Any depth of
  escaping is read, including the doubled form a `repr()` of such a payload produces, and a
  closing quote is never taken from the end of a backslash run, so an escaped inner quote cannot
  end its enclosing value early.
