- 2026-11-06 — **PR bodies are no longer judged from a transiently empty read (#2316)**:
  the wipe that emptied PR bodies was diagnosed as no wipe at all — no workflow or
  script in the repo saves or restores PR body snapshots (the release PR is the only
  body ever written, by `scripts/ci_release.py`). The empty bodies were reads landing
  in a write's in-flight window: a PR read in its first minutes, or while its body is
  being edited, can come back empty and later reads do not (#2313 flip-flopped between
  reading links and none within three minutes). Hygiene hard-failed "The PR body links
  no issue" and pr-status labelled `pr/no-issue` from those reads. `ci_api.settled_pull`
  now re-reads a PR up to 3 times, 3s apart, while its body is empty before hygiene
  certifies anything (a genuinely body-less PR fails the same checks, one settle window
  later), and pr-status.yml re-reads on the same rule before computing labels, logging
  body length on every touch; offline tests cover settle, fail-still-empty and
  no-retry-when-present in `tests/ci/test_ci_api.py`, and the workflow guard in
  `tests/ci/test_workflow_draft_skip.py`.
