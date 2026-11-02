- 2026-11-02 — **A System-1 ask that names no deadline now carries its bound, so the gate
  cannot queue past it (#154)**: `PooledAgent` stamps a System-1 ask that names no deadline with
  the wall bound it already had — its own `AskBudget.max_seconds`, else the deployment's
  `ask_seconds` (#564, the same value the call policy applies) — and keeps a deadline the Core
  set. The pool therefore refuses a slot that arrives too late for a gate ask as well as for the
  exit check, with `BudgetExhaustedError` and nothing sent, and the Ingestor records the miss by
  rule instead of holding the event behind a busy System-1 lane. System 2 is untouched: open work
  has no deadline to miss, so its queue waits exactly as it did before.
  `tests/hyper_agent/adapters/agents/test_pool.py` covers the stamped bound, a task's own budget,
  a Core deadline and the unbounded System-2 wait; the new
  `tests/core/ingestor/test_gate_under_flood.py` floods System 2 and shows the gate still
  answers, then saturates the System-1 lane and shows the gate refused inside its bound. No
  rate limit and no change to retries, per-attempt timeouts or money budgets.
