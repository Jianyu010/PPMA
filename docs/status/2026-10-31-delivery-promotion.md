- 2026-10-31 — **A withheld publication is activated by the owner's policy, per target scheme
  (#2211)**: a delivery target may publish without activating (a draft PR starts no CI) and
  reports `DeliveryReceipt.withheld`; the Runtime records `promotion`
  (`none|pending|promoted|failed|skipped`) on the delivery record and applies
  `PPMA_DELIVERY_PROMOTION` (`<scheme>=auto|ask|never`, default `ask`) through the new
  `PromotableDelivery.promote`, with the owner route `POST /_local/deliveries/{id}/promote`
  for a pending or failed one. Activation is a separate committed fact: a failed promotion
  leaves the delivery `succeeded`, promotion is idempotent per delivery, and it binds the
  published head. The GitHub target marks a draft ready by GraphQL node id and verifies by
  read-back, because the mutation takes no expected SHA (ADR-0051); an already-ready PR is a
  no-op. Records written before the change parse unchanged. The port speaks in
  `withheld`/`promote`, not drafts, so a mail, docs or calendar target reuses the policy, the
  record and the route (ADR-0049, ADR-0053). A promotion addresses the withheld URL the target
  named (falling back to the receipt's), binds one opaque revision token rather than a SHA, and
  the owner route and a repeated confirmation share one per-delivery lock key, so one
  publication is activated once and a target's own revision still commits a record that parses.
  A target's identity folds its scheme (case-insensitive for every scheme) and, below it, only a
  GitHub repository name, so one publication is one record and one lock however it is written.
  Offline fake-target and fake-HTTP tests cover
  auto/ask/never, idempotency, failure and head mismatch; no real model or network call.
