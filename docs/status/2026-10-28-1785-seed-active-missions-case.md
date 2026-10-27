- 2026-10-28 — **The first active scenario case (#1785)**: `missions-delegation/real-engine-request-to-review`
  is seeded `active` under spec §10's bootstrap rule. It passed live on the Nightly-proven SHA
  `20628df6` in Weekly run 40544386673 (`missions-weekly`, case hash `e2a4ce42…`). This is a
  prerequisite for D4's ≥1 counted pass, not the pass itself: D4 stays unreachable until the
  Weekly runner no longer fails closed on the documented-only live-row cases (#1785's other items).
