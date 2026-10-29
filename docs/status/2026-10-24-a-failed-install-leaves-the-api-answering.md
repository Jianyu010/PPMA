- 2026-10-24 — **A download that dies leaves the API path answering (#773 §20 D06)**: the case's
  first two clauses were covered (a shortfall is refused with both numbers before bytes are pulled,
  a dead transfer ends `failed/download_failed`), but the clause that matters to the owner was not:
  "API 仍可用". It is now driven through the composed chain. A download stops mid-walk, and the
  owner's next question is answered by the API in one call — no switch, no failure, and the install
  record is byte-identical afterwards, so nothing resumed, retried or cancelled the job behind their
  back. The failure stays on the job: the local engine still reads `not_installed` with nothing
  bound, `installed_model` is `None`, nothing is reported removable or reclaimable, and the shadow
  store names `no-local` — so a half-walked job cannot be mistaken for a model on disk, and its
  failure is never smeared onto the routing counters as if the API had been an outage.
