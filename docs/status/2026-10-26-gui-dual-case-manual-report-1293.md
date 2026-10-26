# #1293: independent bilingual browser evidence for both seeded GUI cases (2026-10-26)

The manual main-only `.github/workflows/gui-report.yml` now invokes the
checked-in `web-request-box` and `settings-controls` case manifests
independently. Each produces EN/ZH normal and broken-route results with a
fresh disposable fake PPMA server per run, and a separate report directory.
The SHA-bound validator additionally checks that each report names the
expected case manifest; cross-case reuse is a failure. Offline tests cover
case swaps, missing case paths, and optimized Python execution.

This is **report-only** work. No browser is installed by PR `make check`;
the manual job is not a release or merge gate. Owner D7 (#1283) reserves a
separate bounded fake-profile nightly lane, but scheduling and promotion
remain disabled until the host runner hook admits the main-only workflow,
the Linux `ppma-gate` has run both cases successfully on an exact main SHA,
and the #1284 scenario executor has a trusted GUI adapter. These two
reservoir cases remain `weekly/probation/documented` and NOT_RUN.

Still missing for #1293: the actual gate-host run and evidence artifacts,
an independent budgeted fake nightly lane, the live-engine
configure-model → Test → request → feed-answer main path, and weekly
coverage of all Settings/Privacy/Backup/export/Apps/Engines controls.
Electron and native question windows remain manual under #1288.
