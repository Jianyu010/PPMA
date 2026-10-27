- 2026-10-27 — **An approved repository reaches a mission's workspace (#862, part of #1492)**:
  `PPMA_MISSION_REPOS` maps `owner/repo` to a local Git work tree the owner approved. A dispatch
  whose work is a `code://github/<owner>/<repo>/issues|pulls/<n>` key gets that repository's
  tracked `HEAD` staged at `repo/` before the harness runs — no `.git` directory, no
  credentials. The mission reads and edits the checkout and returns changed files as artifacts;
  it cannot commit, push or open a pull request, and the result remains a proposal for Core
  review. A staging failure is reviewed as a failed run; a resumed attempt keeps its checkout.
