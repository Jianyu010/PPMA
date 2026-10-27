- 2026-10-28 — **What is now true (#161)**: the conformance kit now covers the last three wrappers that
  had no subclass. ``ClearedAgent`` runs the suite over an engine cleared for every label, so the
  trust check is proven to forward an answer unchanged and to refuse only what it may not see
  (R8); ``PooledAgent`` runs it through the service-class pool, whose queueing and deadline refusal
  are tested where the pool lives; ``RuntimeAgent`` runs it through the main slot, with the
  honesty check expecting the slot engine's mark rather than ``runtime`` itself, since the runtime
  routes and does not answer. Every adapter under ``adapters/agents`` now either subclasses the
  kit or states why it is judged directly instead (``CallPolicyAgent`` exists to retry, which R7
  forbids an adapter from doing).
