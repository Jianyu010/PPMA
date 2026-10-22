- 2026-10-22 — **An app's record stays until its app changes it (#1122)**: primitives rule 10
  (ADR-0025 Amendment 1, proposed): neither the user's words nor another app retires an
  `origin: app` entry, and the Core (a let-go, a trim) retires it only once its `until` has passed;
  only the app gives it an `until` or brings one forward. A user's `supersede` of an app's record
  is applied as a `contradict`. A trim can no longer retire a calendar event the user wants moved
  as "stale", so the Commander keeps the `event_id` it needs for `eventkit.move_block`.
