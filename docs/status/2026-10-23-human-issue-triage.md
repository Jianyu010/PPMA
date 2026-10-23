- 2026-10-23 — **A human-filed issue is marked "no bot" and handed to the maintainer (#1260)**:
  `.github/workflows/issue-triage.yml` runs on `issues: opened` and, when the author is not a bot,
  applies `agent/human-only` and `status/review-needed` together in one call (repairing an issue
  that carries only one of them), assigns the owner `.github/CODEOWNERS` names for a catch-all
  rule when nobody is assigned, and posts one marker comment that @-mentions them. A re-run is
  idempotent — the labels and assignee are kept and the comment is edited in place — so a
  maintainer who deliberately removes one label is not overridden; dispatching the workflow again
  is what repairs the pair, and the search for the reminder comment pages through an issue's
  comments, so a busy issue does not grow a second one. Bot-authored issues (dependency bumps,
  nightly/CI failures, review follow-ups) are left alone, as is an issue already carrying
  `agent/ok`: a maintainer's grant outranks the automation, which neither contradicts nor revokes
  it: the issue is read again just before the writes and the assignees once more just before the
  assignment, so an `agent/ok` grant or a claim landing in the meantime is honoured. Only a 422
  (a login GitHub will not assign) is tolerated, announced as a warning with the reminder left in
  place; any other assignment failure fails the run once the reminder has landed.
  This is the one
  automation allowed to set `agent/human-only`, which
  `scripts/ci_issue_autonomy.py` already treats as a veto, and `scripts/ci_autolabel.py` no longer
  reads that label as "a human labelled this", so a person's issue still gets its type, source and
  priority from the labeller.
