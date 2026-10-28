- 2026-10-28 — **A nightly tag publishes a prerelease (#1896)**: The nightly's `tag` job now
  publishes a GitHub Release for the tag it created — same version, the tagged commit, a body with
  each job's result and the run URL, `prerelease: true`, `make_latest: "false"` — so the releases
  page shows every proved night, newest first. *Latest*, the dashboard's `latest`, the signed
  connectors (`scripts/ci_connectors.py` filters `X.Y.0`) and `scripts/ci_release.py` are
  unchanged; the nightly release has no asset, so a `Z > 0` install is still offered no connector
  download. The release is created once (a 422 is read back and left alone), a tag on another
  commit publishes nothing, and a failed release call warns without losing the tag, which stays
  the source of truth for both installers (they read tags, not releases). One release a night
  would push the newest stable out of the dashboard's finite release windows, so the project and
  incremental collectors keep it (`gsb/project.collect_releases`, `gsb/incremental_project.
  release_window`) and the ops card keeps it too (`gsb/collectors._newest_stable`: the page, then
  GitHub's latest, then one wider page — a contracts release can be *Latest* — and its assets
  count in the card's downloads while its cadence stays the stable releases' own); otherwise
  `gsb.morning` would owe a release every night.
  The README's *Install the PPMA app* now documents `PPMA_CHANNEL=nightly`, the newest
  `ppma-vX.Y.Z` build, with `stable` kept as the biweekly channel. Offline tests:
  `tests/ci/test_ci_nightly_tag.py`, `dashboard/tests/test_release_window.py`.
