- 2026-10-29 — **A mail assignment keeps one surface entry (#1279)**: `gmail.assignment_notice`
  now carries the assignment's own id — the connector's stored key for one thread and one task
  (#1003) — so the Core attaches an app handle (ADR-0046 point 2) to the entry the report landed
  on. A later notice of the same assignment, a moved deadline for instance, then takes the Core's
  existing update path (`replace` for a situation, #697) instead of adding a second entry, so the
  surface keeps one line per assignment instead of one per state of it. The id is the stored key
  rather than a fresh hash, so a reply that rewords the task keeps folding onto the assignment the
  connector already reports. The fold stays per assignment, not per thread: two tasks in one
  thread remain two items, and a thread's messages that read as coursework are still reported once
  per task. The payload schema is the connector's own, so no `contracts/` change; `gmail.message_received`
  and the local Git events name no item and are unchanged.
