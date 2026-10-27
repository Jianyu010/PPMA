- 2026-10-28 — **What is now true (#161)**: the conformance kit runs over the last two `Agent`
  adapters under `adapters/agents`, so the done-when's "every adapter" holds with no exception but
  `CallPolicyAgent` (which exists to retry, the one thing R7 forbids an adapter to do).
  `MoneyAgent` runs the suite with a ledger that admits every attempt, and a paid ask is shown to
  answer by R1 while its attempt is reserved and, with no reported cost, kept rather than refunded;
  `ShadowAgent` runs it with shadowing on for every probe ask, so the rule proven is the one that
  matters — the caller's answer is the live engine's. The second engine answers a payload the
  kit's schema refuses, so a wrapper that returned or raised the shadow's result fails R1 instead
  of passing on two identical engines.
  This corrects the earlier entry's claim that every adapter already had a subclass: `MoneyAgent`
  and `ShadowAgent` did not.
