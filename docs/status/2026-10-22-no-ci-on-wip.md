- 2026-10-22 — **Work in progress takes no runner and no review tokens (#1217)**: OpenCode Review
  no longer runs on `push`, so a branch with no PR is not reviewed and a push to a draft takes no
  `opencode-review` runner job; the first review comes with `ready_for_review`, the
  `opencode-review` label or a dispatch. PR status skips a draft's events except
  `converted_to_draft` (which drops `pr/ready`) and skips skipped upstream runs. CI, PR hygiene
  and the Gate already skipped drafts.
