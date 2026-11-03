- 2026-11-04 — **connector-smoke nightly rows exist (#2045)**: the new `connector-smoke`
  scenario gives every Linux-capable shipped connector one required-row nightly sense or
  effect smoke through its real connector code and its checked-in stub upstream — gcal,
  gmail, anki, obsidian and feishu sense rows with cursor dedup across two syncs; outlook
  and code effect rows asserting the executed outcome against the actual upstream write; a
  gmail revoked-grant row observing token revocation through the real SDK/PPMA boundary with
  zero effects; and an honest macOS-only EventKit manual checklist (owner decision 6:
  EventKit stays an optional Mac row, never on the headless-Linux required row). Every
  `upstream.json` receipt is labelled `SYNTHETIC`, never external-provider E2E. Link/unlink
  stays with the tier-1 `make conformance-linking` gate and the `linking-native-app`
  scenario, cited as in-suite evidence. `tests/scenarios/connector_smoke_entrypoint.py`
  generalizes the #2050 in-process pattern; each smoke runs in 2–35 s on the fake row.
  Nightly fake admission: `NIGHTLY_FAKE_MINUTE_BUDGET` 45 -> 120 (the coordinated target the
  parallel M6 sessions agreed in the shared notes; this PR's 8 rows reserve 48 of the 75
  added minutes; flagged for owner review in the PR). Real receipts: pending the nightly lane.
