- 2026-11-01 — **The Feed shows a withheld publication and activates it in one click (#2223)**:
  a delivery record in `promotion: pending` is listed as a card that waits for the owner — in the
  "Needs you" section, with its target and an **Activate** button — instead of a delivered notice
  reading "Publishing…" (ADR-0053). The item carries its own `delivery_id`, `target`, `promotion`
  and `promotion_kind`, so the page activates exactly the record it names through the owner route
  `POST /_local/deliveries/{id}/promote`, never a second door, and one click sends one request.
  A refusal says why (`Not activated: …`) and stays retryable; a settled record returns to an
  ordinary delivered card with the pull-request link, and a failed activation shows its reason
  instead of hiding behind the URL. A waiting activation cannot be dismissed before it is decided,
  because the inbox only clears `delivered` notices (`_shown_dismissed`).
