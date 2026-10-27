- 2026-10-27 — **#1284 the Weekly rollback checkpoint has its one writer**: a finished
  `cadence-evidence.yml` run on `main` is now observed by `.github/workflows/weekly-checkpoint.yml`,
  a `workflow_run` job that fetches only trusted main scripts (never candidate or PR code),
  re-authenticates the run's required jobs, steps and three artifact ZIPs, re-verifies the proven
  Nightly through the Actions API (exact SHA, `main` ancestry, `check`/soak/live) and only then
  creates `weekly-YYYY-MM-DD` once through `scripts/ci_cadence_refs.create_weekly_checkpoint`
  (`scripts/ci_cadence_checkpoint.py`, `--policy-approved` is the literal #1283 D11 approval). The
  date is the source run's own UTC creation day, an existing tag on another SHA is reported and
  never moved, a rerun at the proof boundary is `BLOCKED`, and the receipt records the proof
  manifest digest, the tag and whether this run created it. The receipt's `scenarios`/`soak`/`live`
  step map is the proof's evidence rather than a constant: every scenario row must be labelled
  counted or not, D4's bar needs at least one counted (active) PASS, and the proven Nightly is
  re-authenticated by run and attempt, both bound into the manifest digest. If the trusted-script
  fetch or the writer fails, a fail-closed `BLOCKED` receipt is still uploaded. It freezes no
  biweekly candidate, authorizes no stable release, writes no gate status and does not touch #527;
  `weekly-proof.yml` stays read-only and now also exposes the authenticated Nightly identity. The
  new workflow is also on the `ppma-gate` allowlist in `tools/ci/gate-job-started`, so it needs the
  same host hook refresh (`sh tools/ci/install-nightly-timers jump@hp-laptop`) that the Weekly lane
  itself waits on. No real checkpoint exists yet: the Weekly lane still needs a green run on the
  host runner.
