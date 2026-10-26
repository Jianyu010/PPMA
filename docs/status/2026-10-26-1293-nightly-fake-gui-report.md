# 2026-10-26 — #1293 synthetic GUI report on real Nightly

Part of #1293. The previously manual `.github/workflows/gui-report.yml` is now
reusable by `nightly.yml` once per authenticated real night, main ref only,
after the existing duplicate-night guard. It runs Playwright/Chromium against
fake-profile disposable PPMA servers, records both EN/ZH GUI controls and the
case-bound screenshots/receipts, and uploads a 7-day artifact.

**Evidence policy:** synthetic GUI is explicitly **report-only**. Failure,
missing receipt, failed validation, or upload failure is summarized as
`BLOCKED/FAIL`, not `PASS`. Only a complete synthetic run is described as
`OBSERVED_PASS`; a Nightly soft-failure cannot weaken the existing
`check/soak/live` release-tag guard. Manual GUI dispatch keeps hard failure.
No network calls to a real model, no PR CI browser job.

**Remaining work:** real `ppma-gate` first execution and inspected artifact on
an actual Nightly SHA; live-profile configure model → Test Connection → request
box → answer/feed completion, Settings all-controls weekly coverage and
reliable control effects, Windows/Electron manual sign-off (#1288). Keep #1293
open until those evidence-backed checks pass. This change does not close #1284:
its Weekly full run and owner-authorized rollback checkpoint are separate.

2026-10-26 follow-up: merged current main after #1527 was accepted, retaining
its canonical GUI worker and both exact-SHA/zero-call receipts. The report-only
job now has a 90-minute cap (artifact headroom) and uses the uv-managed Python
for receipt verification. F1 High is addressed by integrating merged #1527;
F2/F3 Medium have inline `待处理` replies. Real trusted Chromium artifacts
and release-independent Nightly observation are still pending.
