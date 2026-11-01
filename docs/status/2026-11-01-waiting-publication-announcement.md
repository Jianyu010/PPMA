- 2026-11-01 — **A publication that waits for the owner is announced (#2232)**: the desktop's
  release timer used to read stored commands only, so a card the Feed already showed — a
  publication the target withheld, or one PPMA could not activate — could sit there forever
  without ever becoming a banner. `Core.release_interruptions` now takes an optional `needs`
  source: a callable from a space to the items that ask the owner for something and are not
  commands. The composition point supplies it (`api/inbox_delivery.InboxDelivery.waiting` reports
  deliveries whose promotion is `pending` or `failed`), so the Core still knows nothing about a
  delivery store, and the Core keeps the budget: quiet hours, the daily cap per proactivity level
  and one durable reservation per id apply to these items exactly as they do to questions. A
  source that raises, or one this install does not have, releases exactly what it released before.
  A waiting item is a candidate only while it asks — activation makes it `promoted` and it stops
  arriving — and it carries its own `expires_at` when it has one, because a publication waiting on
  a person does not expire the way a question does. On the desktop side `announceable()` no longer
  drops a `pending` notification outright: a card carrying `promotion: "pending"` is announced,
  because the next move is the owner's activation and a banner is how they learn that (ADR-0053).
