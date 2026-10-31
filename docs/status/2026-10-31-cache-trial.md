- 2026-10-31 — **A controlled cold/warm cache trial (#1959)**: `scripts/ci_cache_trial.py` sends
  three shapes to one OpenAI-compatible model on one runner — `cold` (a prefix nonce of its own
  per trial), `warm-identical` (the same request repeated) and `warm-append` (a conversation
  grown one line at a time) — with three independent trials per shape, so the question a
  Nightly's single cache-read ratio cannot answer is separated: nothing to reuse, or the
  provider declined to. Prompts are synthetic and the report keeps counts and latencies only.
  `--plan` prints the call plan and sends nothing; a live run needs
  `--authorize RUN_BOUNDED_CACHE_TRIAL` and a `--max-calls` ceiling the plan fits under, or it
  stops before the first call, and a provider that reports no cache field leaves its shape
  `UNREPORTED` with the attribution `UNATTRIBUTED`, never a zero. Every prompt carries the
  run's own id, because a provider's cache outlives the process: a rerun of the same text would
  otherwise start warm and its `cold` shape would measure the previous run. A call that fails —
  an HTTP error, a timeout, or a 200 carrying an error envelope — ends the run instead of being
  retried or counted, and what it already bought is still written as a `PARTIAL` report.
