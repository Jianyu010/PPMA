- 2026-10-28 — **What is now true (#161)**: the money and shadow conformance suites watch the
  adapter, not only its answer, closing the four follow-ups #1806's review left. `_AdmittingLedger`
  keeps one ordered log with the engine's ask, so a terms-free kit ask is shown to reach the ledger
  as nothing but that ask (F2), a paid one is shown to reserve *before* egress (F5), and an
  unreported cost is shown to be kept as unknown — neither settled at zero nor released (F6). The
  shadow suite gains a test whose second engine blocks on an event: the caller's answer comes back
  first, the sampled question really reaches that engine, and the joined record is written once it
  is released (F4).
