- 2026-10-27 — **The release matrix's support-claim inventory now names every backend and
  scenario family it does not claim (#1288)**: `docs/specs/release-matrix.md` §"Support claims and
  what proves them" gained three rows — the opt-in `jiuwenswarm` A2A backend (no v1 row; its live
  evidence needs a provisioned gateway), native app linking through the real bridge (manual
  checklist only, no automated row) and the `missions-*` scenarios (no v1 row names one; a
  receipt's `source_digest` pins whatever the lane ran). The inventory is what the biweekly does
  and does not claim, so an absent row is now visible instead of implied; the manifest, the
  validator, every gate and `release_allowed: false` are unchanged, and #1288 still needs real
  Windows/macOS sign-offs and the #1283 release-policy decision.
