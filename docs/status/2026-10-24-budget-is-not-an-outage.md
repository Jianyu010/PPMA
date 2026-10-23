- 2026-10-24 — **A budget refusal no longer buys a second target (#773)**: the router treats an
  exhausted money, token or ask-time budget as the owner's policy rather than an engine outage, so
  `BudgetExhaustedError` reaches the Core with its own reason instead of a second engine being paid
  to refuse the same way; only availability failures (transient, timeout, transport, clearance
  refusal) still switch, once (§20 R09).
