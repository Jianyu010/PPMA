- 2026-10-31 — **A mission artifact is found by its file name, not only its workspace path
  (#1388)**: `core.artifacts.MissionArtifacts.recent` matches a file the turn names as a whole
  name — its stored workspace-relative path first, then its own file name — so a report saved
  under `reports/brief.md` still answers "where is brief.md?" once it leaves the fifty-dispatch
  recency window, `update.md` no longer counts as naming `date.md`, and an unspaced turn such as
  `meeting-brief.md的链接` still names the file. The rest of #1388 landed earlier (PR #1390, main
  via #1477): bounded committed-artifact context in request-box replies, the authenticated loopback
  download route, and the Feed's download buttons. Offline regression:
  `tests/core/test_artifacts.py`.
