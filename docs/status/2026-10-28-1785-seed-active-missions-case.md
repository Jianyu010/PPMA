- 2026-10-28 — **The first active scenario case (#1785)**: `missions-delegation/real-engine-request-to-review`
  is seeded `active` under spec §10's bootstrap rule. It passed live on the Nightly-proven SHA
  `20628df6` in Weekly run 40544386673 (`missions-weekly`, case hash `e2a4ce42…`), so a Weekly can
  now meet D4's ≥1 counted pass. It does not create a checkpoint by itself: the runner still fails
  closed while documented-only live-row cases remain (#1785's other items).
