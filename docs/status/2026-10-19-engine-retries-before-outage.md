- 2026-10-19 — **A rate limit no longer disconnects the configured engine (#852)**: the call
  policy now runs per slot inside the runtime agent, so a 429, timeout, 5xx or dropped connection
  is retried (2, 4, 8, 16 s) before it can count as an outage; only a failure that outlasts the
  retries, or a refused key or provider, parks work and marks the slot failing. Test connection
  asks with `max_tokens` 1024, so a reasoning model has room to answer.
