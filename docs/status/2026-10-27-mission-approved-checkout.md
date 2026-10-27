- 2026-10-27 — **An approved repository reaches a mission's workspace (#862, part of #1492)**:
  `PPMA_MISSION_REPOS` maps `owner/repo` to a local Git work tree the owner approved. A dispatch
  whose work is a `code://github/<owner>/<repo>/issues|pulls/<n>` key gets that repository's
  tracked `HEAD` staged at `repo/` before the harness runs — no `.git` directory, no
  credentials. The mission reads and edits the checkout and returns changed files as artifacts;
  it cannot commit, push or open a pull request, and the result remains a proposal for Core
  review. The export runs inside the dispatch under its remaining wall clock (300 s at most) and
  is refused past 512 MiB; it reaches `repo/` only when complete, so a resumed attempt keeps the
  checkout it was working on and never adopts a torn tree. A staging failure is reviewed as a
  failed run on the managed and the legacy path alike, so a claimed attempt never stays without a
  dispatch result. Dot-only `owner`/`name` components are refused at startup.
